async function checksum(blob) {
  const bytes = new Uint8Array(await crypto.subtle.digest('SHA-256', await blob.arrayBuffer()))
  return Array.from(bytes, b=>b.toString(16).padStart(2,'0')).join('')
}

// Resume uses the server cursor. No optimistic block confirmations.
async function transfer(api, draft, file, {role, old, resume, restore, checkVisual}, report) {
  report('核对文件')
  const suffix = file.name.split('.').pop().toLowerCase()
  const hash = await checksum(file)
  if (restore) {
    const found = restore.find(x=>x.total===file.size && x.checksum===hash)
    if (!found) throw Error('mismatch')
    return found
  }
  if (resume && (resume.total!==file.size || hash!==resume.checksum)) throw Error('mismatch')
  if (!resume && role==='VISUAL' && checkVisual) await checkVisual(hash,file.size,old)
  const upload = resume?.version || (await api('drafts/open',{
    draft, request:crypto.randomUUID(), role, suffix, size:file.size,
    checksum:hash, replaces:old || null
  })).upload
  const key = {draft,upload}
  let cursor = await api('drafts/progress',key)
  while (cursor.offset < cursor.total) {
    const {offset,block,total} = cursor
    const part = file.slice(offset, Math.min(total, offset+block))
    report(`传输中 · 已确认 ${Math.floor(offset*100/total)}%`)
    cursor = await api('drafts/chunk',part,'PUT',{
      'X-SHA256':await checksum(part),'X-Draft':draft,'X-Upload':upload,'X-Offset':String(offset)
    })
    if (cursor.offset!==offset+part.size) throw Error('offset')
  }
  report('传输完成 · 正在校验内容')
  const result = await api('drafts/finish',key)
  if (result.state!=='VALID') throw Error('incomplete')
  return {...result, checksum:hash, role:resume?.role||role}
}

// Only user-picked, confirmed files produce browser object URLs.
async function localFile(file, role) {
  let peaks
  if (role==='NARRATION') {
    try {
      const audio = await new OfflineAudioContext(1,1,16000).decodeAudioData(await file.arrayBuffer())
      const samples = audio.getChannelData(0)
      peaks = Array.from({length:144}, (_,i)=>{
        let max=0
        for(let j=Math.floor(i*samples.length/144); j<(i+1)*samples.length/144; j++)
          max=Math.max(max,Math.abs(samples[j]))
        return Math.min(1,max)
      })
    } catch { /* The server-validated duration remains available without a decoder. */ }
  }
  if(role==='VISUAL'&&/\.(mov|mp4)$/i.test(file.name))return {blob:file,name:file.name}
  return {url:URL.createObjectURL(file),name:file.name,peaks}
}

function planFor(count,voices,groups) {
  // Keep user groups even if no voice uses the entire group yet.
  const base = groups.map(ids=>({
    visuals:ids,
    voices:voices.filter(v=>ids.every(k=>v.allowed.has(k))).map(v=>v.version)
  }))
  const rules = voices.map(v=>{
    const included = new Set(base.filter(g=>g.voices.includes(v.version)).flatMap(g=>g.visuals))
    return {voice:v.version,add:[...v.allowed].filter(k=>!included.has(k)),exclude:[]}
  })
  return {count,groups:base,rules}
}

function allowedFor(plan,version,valid) {
  const ids=new Set()
  for(const g of plan.groups||[]) if(g.voices.includes(version))
    for(const k of g.visuals) if(valid.has(k)) ids.add(k)
  for(const rule of plan.rules||[]) if(rule.voice===version) {
    for(const k of rule.add) if(valid.has(k)) ids.add(k)
    for(const k of rule.exclude) ids.delete(k)
  }
  return ids
}

function verifyReview(review, count, voices, visuals) {
  const byVoice=new Map(voices.map(v=>[v.version,v]))
  const assets=new Map(visuals.map(v=>[v.version,v.asset]))
  if (review.targets.length!==count) throw Error('stale')
  review.targets.forEach((t,i)=>{
    const v=byVoice.get(t.narration.version)
    if (!v || v!==voices[voices.length===1?0:i] || t.number!==i+1 || t.narration.asset!==v.asset || v.samples!==t.samples ||
        v.rate!==t.rate || !v.allowed.size || v.allowed.size!==t.allowed.length ||
        new Set(t.allowed.map(a=>a.version)).size!==v.allowed.size ||
        t.allowed.some(a=>!v.allowed.has(a.version) || assets.get(a.version)!==a.asset))
      throw Error('stale')
    if(voices.length>1) byVoice.delete(v.version)
  })
}

// A source can reserve a decoder even when preload is none. Keep the File
// for review but lease its object URL only while the tile is active.
function bindTiles(grid, files){
  const active=new Map(), visible=new Set()
  let observer, disposed=false
  function detach(video){
    const url=active.get(video)
    if(!url)return
    active.delete(video)
    video.pause()
    video.removeAttribute('src')
    video.load()
    URL.revokeObjectURL(url)
    video.previousElementSibling.hidden=false
  }
  function attach(video, requested=false){
    if(disposed||!video||!grid.isConnected||!grid.contains(video))return
    const file=files.get(video.closest('.tile').dataset.id)?.blob
    if(!file)return
    if(active.has(video)){
      if(requested){
        const url=active.get(video)
        active.delete(video)
        active.set(video,url)
      }
      return
    }
    if(active.size>=4){
      if(!requested)return
      detach(active.keys().next().value)
    }
    const url=URL.createObjectURL(file)
    active.set(video,url)
    video.preload='metadata'
    video.src=url
  }
  const show=e=>attach(e.target.closest('.tile')?.querySelector('video'),true)
  grid.addEventListener('pointerover',show)
  grid.addEventListener('focusin',show)
  if(typeof IntersectionObserver==='function'){
    observer=new IntersectionObserver(entries=>{
      if(disposed||!grid.isConnected)return
      for(const {target,isIntersecting} of entries){
        if(isIntersecting)visible.add(target)
        else{visible.delete(target);detach(target)}
      }
      for(const video of visible)attach(video)
    })
  }
  for(const video of grid.querySelectorAll('video')){
    if(observer)observer.observe(video)
    else attach(video)
  }
  return ()=>{
    disposed=true
    observer?.disconnect()
    grid.removeEventListener('pointerover',show)
    grid.removeEventListener('focusin',show)
    visible.clear()
    for(const video of active.keys())detach(video)
  }
}

export {bindTiles,transfer,localFile,planFor,allowedFor,verifyReview}
