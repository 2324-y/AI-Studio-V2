import {playButton,watch,mark,dismiss} from './preview.js'
import {home,shell,entry,restricted,staff} from './portal.js'
import {card,stamp,batchNo,queue,steps} from './tasks.js'
import {library} from './outputs.js'
import {feedback,reply,bulletin,management,messages,profile} from './feedback.js'
import {bindTiles,transfer,localFile,planFor,allowedFor,verifyReview} from './transfer.js'

const $=id=>document.getElementById(id),paths={
clip:'M3 10h18v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z M3 10l-1-5 18-3 1 5z M8 4l4 4M14 3l4 4',
tasks:'M4 5h16v15H4z M8 2v5M16 2v5M8 11h8M8 15h5',
sun:'M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.4 1.4M18 18l1 1M19 5l-1 1M5 19l1-1M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0',
moon:'M21 13A9 9 0 0 1 11 3a9 9 0 1 0 10 10',
help:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M9 9a3 3 0 1 1 5 2.2q-2 1.2-2 2.8M12 17h.05',
down:'M6 9l6 6 6-6',plus:'M12 5v14M5 12h14',minus:'M5 12h14',close:'M5 5l14 14M5 19L19 5',
edit:'M4 16L16 4q1-1 2 0l2 2q1 1 0 2L8 20l-5 1zM14 6l4 4',
cloud:'M6 18a5 5 0 0 1-1-9 7 7 0 0 1 13-1 5 5 0 0 1 0 10h-1M8 14l3 3 5-6',
audio:'M2 11v3M6 7v10M10 3v18M14 8v8M18 5v14M22 10v4',
trash:'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7',
video:'M3 4h18v16H3zM7 4v16m10-16v16M3 9h4m10 0h4M3 15h4m10 0h4M7 12h10',
grid:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
tick:'M5 12l4 4L19 6',circle:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M7.5 12l3 3 6-6',
folder:'M3 5h6l2 2h10v13H3zM3 10h18',
settings:'M3 7h4m4 0h10M3 17h9m4 0h5M11 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0m5 10a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
time:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M12 6v6l4 2',
layers:'M12 3L2 8l10 5 10-5zM2 12l10 5 10-5M2 16l10 5 10-5',
spark:'M10 3Q10 12 2 13Q10 14 10 22Q11 14 19 13Q11 12 10 3ZM19 2v6M16 5h6',
play:'M6 4l13 8-13 8z',pause:'M6 5h3v14H6zM15 5h3v14h-3z',
shield:'M12 2l8 3v6q0 7-8 11-8-4-8-11V5zM8 11l3 3 5-5',
upload:'M12 16V3M7 8l5-5 5 5M4 14v6h16v-6',
};
const I=n=>'<svg class="ico" aria-hidden="true" viewBox="0 0 24 24"><path d="'+paths[n]+'"/></svg>',esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');

function art(n,cover){let ord=Math.min(4,n),pieces='';for(let i=ord-1;i>=0;i--){let off=(i-(ord-1)*.5);pieces+='<g transform="translate('+(162+off*35)+' '+(94-off*13)+') skewY(-13)"><rect x="-78" y="-48" width="156" height="96" rx="10" fill="'+(i?'url(#bck)':'url(#frt)')+'" stroke="#80ffda" stroke-opacity="'+(i?.6:1)+'"/>'+(i===0&&cover?'<g clip-path="url(#clip)"><image x="-78" y="-48" width="156" height="96" preserveAspectRatio="xMidYMid slice" href="'+cover+'" opacity=".43" /><rect x="-78" y="-48" width="156" height="96" fill="url(#glare)"/></g>':'')+'</g>'}
return '<svg viewBox="0 0 324 190"><defs><linearGradient id="bck" x2="0.95" y2="0.9"><stop stop-color="#57dfb9" stop-opacity=".65"/><stop offset="1" stop-color="#123c3c" stop-opacity=".8"/></linearGradient><linearGradient id="frt" x2="0.75" y2="1"><stop stop-color="#52c9ac"/><stop offset=".65" stop-color="#156260"/><stop offset="1" stop-color="#072a30"/></linearGradient><linearGradient id="glare" x2=".9" y2=".6"><stop stop-color="#fff" stop-opacity=".15"/><stop offset=".49" stop-color="#fff" stop-opacity="0"/><stop offset=".5" stop-color="#001d27" stop-opacity=".08"/></linearGradient><clipPath id="clip"><rect x="-77" y="-47" rx="9" width="154" height="94"/></clipPath></defs>'+pieces+'</svg>'}



// The active renderer accepts narration only. Legacy drafts remain removable.
const auxiliaryEnabled=false
const audioNotice='暂不支持上传配乐、音效或参考音。内置片头配乐仅用于授权的本机试听。'
const audioBlocked=role=>!auxiliaryEnabled&&['REFERENCE','BGM','SFX'].includes(role)
const legacyAudio=()=>!auxiliaryEnabled&&(draft.others.length>0||draft.pending.some(x=>audioBlocked(x.role)))
const clearAudio='草稿含辅助音轨，请移除或取消对应上传后再提交。'
const roles = {NARRATION:'旁白',VISUAL:'画面',BGM:'配乐',SFX:'音效',REFERENCE:'参考音'}
const modes = {STOP:'系统已停止接单，等待恢复',DRAINING:'正在排空，仅继续已受理任务',MAINTENANCE:'正在维护，请稍后刷新'}
const reasons = {
  duplicate_visual:'草稿中有内容相同的画面素材，请移除重复项或替换素材，核对授权后再提交。',
  duplicate_capture:'不同视频来自同一已登记拍摄来源，请仅选其中一份重新提交。',
  visual_pending:'同一草稿中已有这份素材正在上传，请刷新后续传或取消原上传。',
  unauthorized:'会话已失效，请重新登录。', forbidden:'无法访问，请核对当前账号。', limited:'尝试过多，请稍后再试。',
  invalid:'内容无效或超出当前限制，请检查输入。', taken:'该账号已注册，请更换账号或登录。', full:'当前无法新增账号，请联系管理员。',
  network:'网络中断，结果未确认。请恢复连接后刷新核对。', unavailable:'服务暂不可用，请稍后刷新核对。',
  mismatch:'文件与原内容不符，请重选原文件。', stale:'草稿或授权已变化，请重新打开草稿并核对。', conflict:'请求内容不一致，请刷新核对。',
  format:'格式不支持，请更换文件。',audio_only:'旁白和辅助音轨只支持纯音频。',duration:'超过时长限制，旁白最长 60 秒，请替换。',
  decode:'无法解码，请替换文件。',timeline:'无法确认有效时长，请更换文件。', count_limit:'数量达到上限，请移除或替换已有文件。',
  length:'文件长度有误，请重选。', offset:'上传进度已变化，请刷新后续传。', hash_mismatch:'文件检查未通过，请重选原文件。',
  busy:'操作暂时受限，请核对在办任务或稍后重试。', closed:'操作暂时关闭，请刷新确认草稿和系统状态。',
  space:'存储空间不足，请稍后再试。', batch_limit:'草稿总容量超限，请减少文件。', incomplete:'仍有文件未传完，请续传或取消。',
  expired:'操作已过期，请刷新核对。',empty_pool:'请为每条旁白至少选择一份画面。',storage:'无法保存重试凭证，请允许本页使用会话存储后再提交。'
}
const btn=(act,label,cls='soft',id='',attr='')=>
  `<button class="${cls}" data-act="${act}" data-id="${esc(id)}" ${attr}>${label}</button>`
const icon=(act,glyph,title,id='')=>btn(act,I(glyph),'icon',id,`title="${title}" aria-label="${title}"`)
const field=(name,label,value='',type='text',max='')=>`<label>${label}<input required name="${name}" type="${type}"
  ${max?`maxlength="${max}"`:''} value="${esc(value)}" class="name" autocomplete="${type==='password'?(name==='replacement'?'new-password':'current-password'):'off'}"></label>`
const form=(op,html,go)=>`<form data-op="${op}">${html}<div class="problem" role="alert"></div><button class="primary">${go}</button></form>`
const title=t=>esc(t||'未命名剪辑')
const why=e=>reasons[e.message]||'暂时无法完成操作，请刷新核对。'
const done=s=>['COMPLETE','PARTIAL','FAILED','CANCELLED'].includes(s)
const fmt=t=>{
  const units=Math.round(t*100)
  return String(Math.floor(units/6000)).padStart(2,'0')+':'+String(Math.floor(units%6000/100)).padStart(2,'0')+
    (units%100?'.'+String(units%100).padStart(2,'0'):'')
}
const bytes=n=>n>=1048576?(n/1048576).toFixed(2)+' MB':Math.ceil(n/1024)+' KB'
const pop=$('pop'),app=$('app'),picker=$('picker')
let auth, shelf, draft, audio, action, preview, busy=false, screen='login', timer, generation=0
let selectedJob, cancelKey, toastTimer
const tabs=new BroadcastChannel('studio-auth')
const local=new Map()
const pendingKey=()=>`submit:${auth.actor.user_id}`
const pending=()=>JSON.parse(sessionStorage.getItem(pendingKey())||'null')

function tip(message) {
  clearTimeout(toastTimer)
  $('toast').textContent=message
  $('toast').hidden=false
  toastTimer=setTimeout(()=>$('toast').hidden=true,3600)
}
function warn(message='') {
  $('warning').hidden=!message
  $('warning').innerHTML=message?`<div class="line"><span id="warnText">${esc(message)}</span>${btn('refresh','刷新核对','textbtn')}</div>`:''
}
function popup(heading,body) {
  pop.innerHTML=`<div class="line"><h2 id="heading">${heading}</h2>${icon('close','close','关闭')}</div>${body}`
  if(!pop.open) pop.showModal()
}
function theme(change=false) {
  if(change)document.body.classList.toggle('dark')
  document.body.classList.toggle('day',!document.body.classList.contains('dark'))
  if(change)localStorage.setItem('studio-theme',document.body.classList.contains('dark')?'night':'day')
  if(auth)header()
}
async function api(route,data,method=data?'POST':'GET',extra={}) {
  const stamp=generation
  const binary=method==='PUT'
  const headers={...extra}
  if(method!=='GET') {
    headers['Content-Type']=binary?'application/octet-stream':'application/json'
    if(auth) headers['X-CSRF-Token']=auth.csrf
  }
  let value,response
  try {
    response=await fetch('/v2/'+route,{method,headers,credentials:'same-origin',cache:'no-store',
      redirect:'error',body:binary?data:JSON.stringify(data),signal:AbortSignal.timeout(60000)})
    value=await response.json()
  } catch {
    throw Error(generation===stamp?'network':'obsolete')
  }
  if(stamp!==generation) throw Error('obsolete')
  if(!response.ok) throw Error(value.error||'unavailable')
  return value
}
let unbindTiles,reviewURL
function dropTiles(){
  unbindTiles?.()
  unbindTiles=undefined
}
function dropReview(){
  if(!reviewURL)return
  const video=pop.querySelector('.reviewMedia')
  if(video?.tagName==='VIDEO'){video.pause();video.removeAttribute('src');video.load()}
  URL.revokeObjectURL(reviewURL)
  reviewURL=undefined
}
function release() {
  dropTiles()
  dropReview()
  stopAudio()
  for(const file of local.values()) if(file.url)URL.revokeObjectURL(file.url)
  local.clear()
  draft=preview=action=undefined
}
function clearSession(){
  dismiss()
  flight?.abort()
  films=[]
  notices.clear()
  generation++
  clearTimeout(timer)
  release()
  auth=shelf=selectedJob=cancelKey=undefined
  document.body.classList.add('signedOut')
  $('bar').replaceChildren()
  $('rail').replaceChildren()
  inbox=lastPage=undefined
  filterInbox=''
  picker.value=''
  pop.close()
  pop.replaceChildren()
  app.replaceChildren()
  delete app.dataset.receipt
  $('toast').textContent=''
  $('toast').hidden=true
  warn()
  screen='login'
}
function login(register=false,message='') {
  clearSession()
  app.innerHTML=entry(register)
  app.querySelector('.problem').textContent=message
}
function showProfile(){
  const a=auth.actor
  if(a.role!=='user') return popup('管理员','<p>本工作台不提供管理员代操作。</p>'+btn('logout','退出登录'))
  popup('个人资料',`<p class="long">固定账号 · ${esc(a.login)}</p>`+
    form('rename',field('display','用户名（仅用于显示）',a.display,'text',60),'保存用户名')+
    `<div class="line">${btn('changePassword','修改密码')}${btn('logout','退出登录')}</div>`)
}
let inbox,filterInbox='',lastPage
function header(){shell(auth.actor,screen,shelf,inbox)}
async function resumeSession(session){
  clearSession()
  auth=session
  await visit(auth.actor.role==='admin'?'admin':'home')
}
async function refresh(){
  if(!auth)return start()
  if(screen==='jobs')return jobs()
  if(screen==='work'){
    await syncShelf()
    return openDraft(draft?.id)
  }
  return visit(screen)
}
async function visit(key,quiet=false){
  stopAudio()
  const admin=auth.actor.role==='admin'
  if(!quiet){pop.close();window.scrollTo(0,0)}
  const next=await api(admin?'desk/inbox':'desk/feed',{})
  if(admin){
    const users=key==='users'?(await api('auth/accounts')).accounts:[]
    const overview=key==='admin'?await api('batches/overview',{}):null
    app.innerHTML=management(key,next,filterInbox,users,overview)
  }else{
    await syncShelf()
    const markup=key==='home'?home(auth.actor,shelf,next)+unconfirmed():key==='library'?library(shelf):
      key==='news'?messages(next):profile(auth.actor,next)
    if(!quiet||markup!==lastPage){dropTiles();app.innerHTML=markup}
    lastPage=markup
  }
  inbox=next
  screen=key
  header()
}
async function syncShelf(){
  shelf=await api('studio/mine',{})
  warn(modes[shelf.mode]||(!shelf.accepting?'当前暂不接单，请等待调度就绪。':''))
  return shelf.mode
}
async function start(){
  try {await resumeSession(await api('auth/me'))}
  catch(e){
    if(e.message==='obsolete') return
    if(!auth) {
      login(false,e.message==='unauthorized'?'':why(e))
      if(e.message==='unavailable') {
        try {warn(modes[(await api('studio/mode')).mode]||why(e))} catch {warn(why(e))}
      }
    } else throw e
  }
}
async function run(fn) {
  if(busy) return
  busy=true
  document.body.setAttribute('aria-busy','true')
  try {await fn()}
  catch(e) {
    if(e.message==='obsolete') return
    if(auth && ['unauthorized','forbidden'].includes(e.message)){
      login(false,why(e))
      return
    }
    const out=(pop.open?pop:app).querySelector('form .problem')
    if(out) out.textContent=e.message==='unauthorized'?'账号或密码不正确，请重试。':why(e)
    else {
      pop.close()
      warn(why(e))
      tip(why(e))
    }
  } finally {
    busy=false
    document.body.removeAttribute('aria-busy')
    clearTimeout(timer)
    if(auth && (screen==='work'||['home','jobs','library'].includes(screen)&&shelf?.batches.some(b=>!b.closed))) timer=setTimeout(poll,3500)
  }
}
function poll(){
  if(busy || pop.open || document.hidden) {timer=setTimeout(poll,3000);return}
  run(async()=>{
    if(screen==='jobs')return jobs(true)
    if(screen==='home'||screen==='library')return visit(screen,true)
    const mode=(await api('studio/mode')).mode
    if(mode!==shelf?.mode) {
      if(shelf) shelf.mode=mode
      warn(modes[mode]||'已恢复，请刷新核对草稿。')
      if(draft) settings()
    }
  })
}

const count=()=>draft.voices.length===1?draft.copies:draft.voices.length
const current=()=>draft.voices.find(v=>v.version===draft.focus)
const grouped=()=>draft.visuals.filter(v=>!draft.filter||draft.groups[draft.filter-1]?.includes(v.version))
const visible=()=>grouped().filter(v=>!draft.match||!!current()?.allowed.has(v.version)===(draft.match==='on'))
const incomplete=()=>draft.voices.filter(v=>!v.allowed.size).length
const targetTime=()=>draft.voices.reduce((s,v)=>s+v.sampleTime,0)*(draft.voices.length===1?count():1)
const unsaved=id=>`dirty:${auth.actor.user_id}:${id}`
const label=v=>local.get(v.version)?.name||`${roles[v.role]} ${v.serial} · ${v.suffix.toUpperCase()}`
const allFiles=()=>[...draft.voices,...draft.visuals,...draft.others]

async function openDraft(id, preserve=false){
  const old=preserve&&draft?.id===id?draft:null
  let view={title:'',plan:{},assets:[]}, inventory={items:[]}
  if(id) {
    view=await api('drafts/view',{draft:id})
    inventory=await api('studio/inventory',{draft:id})
    if(inventory.revision!==view.revision) throw Error('stale')
  }
  stopAudio()
  const plan=view.plan, ids=new Set(view.assets.filter(a=>a.role==='VISUAL').map(a=>a.version))
  const valid=inventory.items.filter(item=>item.state==='VALID')
  const assets=view.assets.map(a=>({...a,...valid.find(i=>i.version===a.version)}))
  if(assets.some(a=>!a.suffix)||assets.length!==valid.length) throw Error('stale')
  // Keep local ordering stable while the tab has the selected files.
  const order=new Map([...local.keys()].map((k,i)=>[k,i]))
  assets.sort((a,b)=>(order.get(a.version)??-1)-(order.get(b.version)??-1))
  const serial={}
  const lost=id&&!old&&sessionStorage.getItem(unsaved(id))
  for(const a of assets){
    a.serial=serial[a.role]=(serial[a.role]||0)+1
    if(a.role!=='NARRATION') continue
    const prev=old?.voices.find(v=>v.version===a.version)
    a.allowed=prev?new Set([...prev.allowed].filter(k=>ids.has(k))):
      lost?new Set():allowedFor(plan,a.version,ids)
    a.sampleTime=a.samples/a.rate
  }
  const voices=assets.filter(v=>v.role==='NARRATION')
  const groups=(old?.groups||(plan.groups||[]).map(g=>g.visuals))
    .map(g=>g.filter(k=>ids.has(k))).filter(g=>g.length)
  draft={id,title:view.title,revision:view.revision,voices,groups,dirty:!!(old?.dirty||lost),
    copies:voices.length===1?(old?.voices.length===1?old.copies:!old&&plan.count||1):1,
    visuals:assets.filter(v=>ids.has(v.version)),others:assets.filter(v=>!['NARRATION','VISUAL'].includes(v.role)),
    pending:inventory.items.filter(v=>v.state!=='VALID'),filter:0,issues:old?.issues||[],
    focus:voices.find(v=>v.version===old?.focus)?.version||voices[0]?.version}
  screen='work'
  header()
  draw()
  if(lost) warn('上次授权未保存，已暂停沿用原选择。请重新核对并保存。')
}
function dirty(){
  draft.dirty=true
  sessionStorage.setItem(unsaved(draft.id),'1')
}
async function save(){
  const plan=planFor(count(),draft.voices,draft.groups)
  const view=await api('drafts/view',{draft:draft.id})
  if(view.revision!==draft.revision) throw Error('stale')
  await api('drafts/plan',{draft:draft.id,plan})
  const saved=await api('drafts/view',{draft:draft.id})
  draft.revision=saved.revision
  sessionStorage.removeItem(unsaved(draft.id))
  draft.dirty=false
  settings()
}
function pick(role,options={}) {
  if(audioBlocked(role)) return tip(audioNotice)
  action={role,draftId:draft.id,...options}
  picker.accept=options.restore?'.wav,.flac,.mp3,.mp4,.mov,.jpg,.jpeg,.png':
    role==='VISUAL'?'.mp4,.mov,.jpg,.jpeg,.png':'.wav,.flac,.mp3'
  picker.multiple=!(options.resume||options.old||options.issue)
  picker.value=''
  picker.click()
}
// Keep failures local to this open draft. File names are labels, never identities.
function issueList(area,items){
  const problems=items.filter(item=>item.area===area)
  if(!problems.length) return ''
  return `<div class="options issues" role="alert" data-area="${area}">${problems.map(item=>
    `<div class="line problem" id="issue-${item.id}"><span class="long"><strong>${roles[item.role]||'本机预览'}</strong> · ${esc(item.name)} · ${esc(item.reason)}</span>
      ${item.resume?'':btn('reselect','重新选择','textbtn',item.id)}
      ${icon('dismiss','close','关闭此条提示',item.id)}</div>`).join('')}</div>`
}
async function upload(files){
  if(!files.length) return
  picker.value=''
  const stamp=generation
  const config=action
  if(!draft || !config || config.draftId!==draft.id) return
  if(audioBlocked(config.role)) return tip(audioNotice)
  const target=config.old||config.resume?.version
  const matches=item=>item.id===config.issue||Boolean(target&&item.target===target)
  let firstIssue,warning
  const id=draft.id|| (await api('drafts/create',{})).draft
  draft.id=id
  stopAudio()
  const send=(...args)=>{
    if(stamp!==generation) throw Error('obsolete')
    return api(...args)
  }
  const known=new Set(draft.visuals.map(v=>v.checksum))
  const skipped=[]
  const checkVisual=async(hash,size,old)=>{
    if(!known.has(hash)) return
    // A second tab may already have removed or replaced the earlier version.
    const {items}=await send('studio/inventory',{draft:id})
    const item=items.find(v=>v.role==='VISUAL'&&v.state==='VALID'&&v.version!==old&&
      v.total===size&&v.checksum===hash)
    if(item) throw Object.assign(Error('duplicate_visual'),{duplicate:item.version})
  }
  for(const [i,file] of files.entries()){
    const report=t=>{
      if(stamp!==generation) throw Error('obsolete')
      $('transfer').textContent=`${i+1} / ${files.length} · ${t} · ${file.name}`
    }
    try {
      const result=await transfer(send,id,file,{...config,checkVisual},report)
      if(result.role==='VISUAL') known.add(result.checksum)
      const f=await localFile(file,result.role)
      if(stamp!==generation){if(f.url)URL.revokeObjectURL(f.url);return}
      forget(result.version)
      local.set(result.version,f)
      if(config.old) forget(config.old)
      draft.issues=draft.issues.filter(item=>!matches(item))
    } catch(e) {
      if(['unauthorized','forbidden','obsolete'].includes(e.message)) throw e
      if(stamp!==generation) return
      if(e.message==='duplicate_visual'&&config.role==='VISUAL'){
        skipped.push(e.duplicate)
        continue
      }
      if(['network','unavailable','closed','busy','stale','expired'].includes(e.message)){
        warning=why(e)
        break
      }
      const role=config.role
      const area=config.restore?'preview':role==='VISUAL'?'visual':role==='NARRATION'?'voice':'aux'
      const problem={id:config.issue||crypto.randomUUID(),role,area,target,resume:!!config.resume,
        name:file.name,reason:why(e)}
      draft.issues=draft.issues.filter(item=>!matches(item))
      draft.issues.push(problem)
      firstIssue??=problem.id
      if(e.message==='offset') break
    }
  }
  $('transfer').textContent=''
  await openDraft(id,true)
  if(skipped.length){
    const numbers=draft.visuals.filter(v=>skipped.includes(v.version)).map(v=>v.serial)
    const where=numbers.length?'（与素材 '+numbers.join('、')+' 重复）':''
    const what=files.every(f=>/\.(mp4|mov)$/i.test(f.name))?'视频':'画面素材'
    const text='已跳过 '+skipped.length+' 个重复'+what+where+'。'
    warning=text+(warning|| (files.length>skipped.length?'其他文件已继续处理。':'已保留原素材。'))
  }
  if(warning) {
    warn(warning)
    $('warning').scrollIntoView({block:'nearest'})
  } else if(firstIssue) {
    $('issue-'+firstIssue)?.scrollIntoView({block:'nearest'})
  } else if(!draft.issues.length) tip(config.restore?'已匹配本机预览':'校验完成，请核对可用画面')
}
function forget(k){
  if(local.get(k)?.url) URL.revokeObjectURL(local.get(k).url)
  local.delete(k)
}
function stopAudio(){
  if(audio){audio.pause();audio.removeAttribute('src');audio.load();audio=undefined}
}
function clock(){
  const v=draft?.voices.find(x=>x.version===audio?.idKey)
  if(!v || !$('clock-'+v.version)) return
  const pos=audio.currentTime
  $('clock-'+v.version).textContent=fmt(pos)
  const wave=$('wave-'+v.version)
  if(wave.querySelector('svg')){
    const bars=wave.querySelectorAll('rect')
    for(let j=0;j<bars.length;j++) bars[j].setAttribute('fill',j<bars.length*pos/v.sampleTime?'var(--mint)':'var(--wave)')
  }
  wave.querySelector('input').value=pos
  wave.querySelector('.stem').style.left=Math.min(100,100*pos/v.sampleTime)+'%'
  $('play-'+v.version).innerHTML=I(audio.paused?'play':'pause')
}
function player(v){
  if(audio?.idKey!==v.version){
    stopAudio()
    document.querySelectorAll('.play').forEach(b=>b.innerHTML=I('play'))
    audio=new Audio(local.get(v.version).url)
    audio.idKey=v.version
    for(const event of ['timeupdate','pause','play','ended','seeked']) audio.addEventListener(event,clock)
    audio.onerror=()=>{if(audio?.idKey===v.version) tip('浏览器无法试听，请检查本机解码支持。')}
  }
  return audio
}
function track(v,i){
  const k=v.version,file=local.get(k),multi=draft.voices.length>1,focus=k===draft.focus
  const wave=file?.peaks?`<svg viewBox="0 0 432 48" preserveAspectRatio="none">${file.peaks.map((p,j)=>{
    const h=1+45*p
    return `<rect x="${3*j}" y="${(48-h)/2}" width="2" height="${h}" rx="1" fill="var(--wave)"/>`
  }).join('')}</svg>`:'<span class="muted">波形暂不可用</span>'
  return `<div class="track${multi&&focus?' active':''}">
    ${btn('play',I('play'),'play',k,`id="play-${k}" aria-label="试听或暂停第 ${i+1} 条旁白" ${file?'':'disabled'}`)}
    <div class="trackinfo"><strong title="${esc(label(v))}">${esc(label(v))}</strong>
    <small>${v.suffix.toUpperCase()} · ${bytes(v.total)}</small>
    ${multi?btn('focus',(focus?'正在分配':'分配素材')+' · '+(v.allowed.size?v.allowed.size+' 段':'未分配'),'scope',k):''}</div>
    <div class="wave" id="wave-${k}">${file?wave+`<div class="stem"></div><input type="range" aria-label="定位第 ${i+1} 条旁白" data-voice="${k}" min="0" max="${v.sampleTime}" step="0.01" value="0">`:btn('restore','重选文件试听','textbtn')}</div>
    <span class="time"><b id="clock-${k}">00:00</b> / ${fmt(v.sampleTime)}</span>
    ${icon('replace','edit','替换旁白',k)}${icon('remove','trash','移除旁白',k)}</div>`
}
function tracks(){
  const box=$('tracks'),scroll=box.scrollTop
  box.innerHTML=draft.voices.map(track).join('')||btn('voice','选择音频文件 · 每条最长 60 秒','empty')
  box.scrollTop=scroll
  clock()
}
function draw(){
  dropTiles()
  const {voices,visuals,pending,issues,others}=draft
  const missing=allFiles().some(a=>!local.has(a.version))
  delete app.dataset.receipt
  app.innerHTML=`<div class="line intro"><div class="flex"><h1 title="${title(draft.title)}">${title(draft.title)}</h1>
    ${icon('title','edit','重命名')}<span class="muted tag">草稿</span></div>
    <div class="flex">${btn('drafts',I('folder')+'我的草稿')}${btn('new',I('plus')+'新建草稿')}</div></div>
    <div class="workspace"><div class="left"><section>
    <div class="line headrow"><h2>${I('audio')}旁白音轨 <small>${voices.length} / 20</small></h2>
    <div class="flex actions">${auxiliaryEnabled?btn('aux','辅助音轨','textbtn'):others.length?btn('aux','管理旧音轨 · '+others.length,'textbtn'):''}${btn('voice',I('plus')+'添加旁白')}</div></div>
    ${auxiliaryEnabled?'':`<p class="sub">${audioNotice}</p>`}
    ${issueList('aux',issues)}${issueList('voice',issues)}
    <div class="tracks" id="tracks"></div>
    <div id="transfer" role="status" class="transfer long"></div>
    <div class="options">
    ${pending.map(x=>`<div class="line"><span class="long">${roles[x.role]} · ${x.suffix.toUpperCase()} · 已确认 ${bytes(x.offset)} / ${bytes(x.total)}${audioBlocked(x.role)?'，请取消此上传':'，请重选原文件'}</span>
    ${audioBlocked(x.role)?'':btn('resume','继续上传','soft',x.version)}${btn('drop','取消上传','textbtn',x.version)}</div>`).join('')}</div>
    ${issueList('preview',issues)}${missing?`<div class="now">已保存文件，浏览器需重新选择本机文件才能预览。${btn('restore','恢复预览')}</div>`:''}</section>
    <section><div class="line headrow"><h2>${I('video')}画面素材 <small>${visuals.length} / 100</small></h2>
    <div class="flex actions">${visuals.length?btn('manage','管理素材','textbtn'):''}
    ${btn('visual',I('upload')+'添加素材','outline')}</div></div>
    ${issueList('visual',issues)}
    <div id="now"></div><div id="filters" class="flex filters"></div>
    <div class="gallery" id="tiles"></div>
    <div class="flex manage wrap" id="manage"></div></section></div>
    <aside><div class="asideTitle"><h2>${I('settings')}生成设置</h2></div>
    <div id="art" class="art" aria-hidden="true"></div><div id="settings" class="settings"></div></aside></div>
    <div class="footer">${I('help')}勾选仅授权使用，不保证入片。${restricted?'当前为受限联调。':staff?'请确认有权使用所选资料。':'当前为本机隔离验证。'}</div>`
  tracks()
  gallery()
}
function gallery() {
  const v=current(), set=visible(), selected=set.filter(a=>v?.allowed.has(a.version))
  const all=set.length>0&&selected.length===set.length
  const {visuals,voices,filter,groups}=draft
  const scope=filter?'素材组 '+filter:'全部'
  $('now').innerHTML=v&&voices.length>1?`<div class="now">正在为第 ${voices.indexOf(v)+1} 条旁白选择画面 · ${esc(label(v))}</div>`:''
  $('filters').innerHTML=!visuals.length?'':['全部',...groups.map((_,i)=>`素材组 ${i+1}`)].map((t,i)=>
    btn('filter',(i?I('folder'):I('grid'))+t,'chip'+(filter===i?' sel':''),i,`aria-pressed="${filter===i}"`)).join('')+
    `<div class="push flex">${v?`<b>已选 ${v.allowed.size} / ${visuals.length}</b>`+btn('all',all?(filter?'取消本组':'取消全选'):(filter?'全选本组':'全选'),'textbtn'):'请先添加旁白'}</div>`
  if(visuals.length&&v)$('filters').innerHTML+=['on','off'].map((k,i)=>btn('pickgroup',['已选','未选'][i],'chip'+(draft.match===k?' sel':''),draft.match===k?'':k)).join('')
  const tiles=$('tiles').querySelectorAll('.tile')
  if(set.length && tiles.length===set.length && set.every((item,i)=>tiles[i].dataset.id===item.version)){
    tiles.forEach(node=>{
      const selected=v?.allowed.has(node.dataset.id)
      node.classList.toggle('off',!selected)
      node.setAttribute('aria-pressed',String(!!selected))
    })
  }else{
    dropTiles()
    $('tiles').innerHTML=set.map(a=>{
      const file=local.get(a.version), on=!!v?.allowed.has(a.version), video=['mp4','mov'].includes(a.suffix)
      const media=file?(video?'<video muted preload="none"></video>':`<img src="${file.url}" alt="">`):''
      return btn('toggle',`<span class="pending">${file?(video?'移入或聚焦预览':'预览暂不可用'):'待重选预览'}</span>${media}<span class="check">${I('tick')}</span>
        <span class="label"><em>${esc(label(a))}</em><span class="time">${video?'视频':'图片'}</span></span>`,
        'tile'+(on?'':' off'),a.version,`title="${esc(label(a))}" aria-label="${esc(label(a))}" aria-pressed="${on}" ${v?'':'disabled'}`)
    }).join('')||(visuals.length?'<small>当前筛选无画面</small>':btn('visual','添加视频或图片 · MP4、MOV、JPG、PNG','empty'))
    unbindTiles=bindTiles($('tiles'),local)
  }
  $('manage').innerHTML=visuals.length?
    btn('group','新建素材组')+(filter?btn('ungroup','解散本组','textbtn'):'')+
    (voices.length>1?btn('copyRules','应用至全部旁白')+btn('batch',`批量指定 · ${scope} ${set.length} 段`):''):''
  settings()
}
function settings(){
  const n=count(),single=draft.voices.length<=1, num=new Set(draft.voices.flatMap(v=>[...v.allowed])).size
  const problem=modes[shelf.mode]||(!shelf.accepting?'当前暂停接单':'')||(legacyAudio()?clearAudio:!n?'请先添加旁白':draft.pending.length?'有文件等待续传':
    !draft.visuals.length?'请添加画面素材':incomplete()?`${incomplete()} 条旁白未分配画面`:
    pending()?'有提交尚待核对':shelf.batches.some(b=>!done(b.state))?'已有任务正在进行':'')
  const row=(i,k,s)=>`<div class="line"><span class="flex">${I(i)}${k}</span><strong>${s}</strong></div>`
  const cover=draft.visuals.find(a=>!['mp4','mov'].includes(a.suffix)&&current()?.allowed.has(a.version)&&local.has(a.version))
  $('art').innerHTML=n?art(n,local.get(cover?.version)?.url):''
  $('settings').innerHTML=`<div class="line"><span class="settingName">成片数量</span>${single?`<div class="step">
    ${btn('minus',I('minus'),'',0,`aria-label="减少" ${n<=1?'disabled':''}`)}
    <input type="number" aria-label="成片数量" id="count" min="1" max="20" value="${n||1}" ${n?'':'disabled'}>
    ${btn('plus',I('plus'),'',0,`aria-label="增加" ${!n||n>=20?'disabled':''}`)}</div>`:`<strong>${n} 条</strong>`}</div>
    <p class="sub">${single?'单条旁白可生成 1–20 条成片':'多条旁白各生成 1 条成片'}</p>
    <div class="rows">${row('layers','可用画面',num+' 段')}${row('time',single?'单条时长':'旁白数量',single?fmt(draft.voices[0]?.sampleTime||0):n+' 条')}${row('clip','目标总时长',fmt(targetTime()))}</div>
    <div class="flex ready">${I('shield')}${problem||'批内画面去重 · 质量优先'}
    ${draft.dirty&&n&&!incomplete()&&!draft.pending.length?btn('save','保存授权','textbtn'):''}</div>
    ${btn('review',I('spark')+'提交剪辑'+(n?' · '+n+' 条':''),'primary','',problem?'disabled':'')}`
}

async function review(){
  if(legacyAudio()) return tip(clearAudio)
  await save()
  const value=await api('batches/review',{draft:draft.id})
  verifyReview(value,count(),draft.voices,draft.visuals)
  preview={draft:draft.id,review:value.review,request:crypto.randomUUID()}
  if(value.originals) preview.originals=value.originals
  popup('核对剪辑清单',`<p>目标 ${count()} 条 · 总时长 ${fmt(targetTime())}，非生成耗时。${restricted?'仅限获准范围。':staff?'请核对授权范围。':'仅限本机隔离验证。'}</p>`+
    value.targets.map(t=>`<details class="poprow"><summary>第 ${t.number} 条 · ${esc(label(draft.voices.find(v=>v.version===t.narration.version)))} · 版本 ${esc(t.narration.version.slice(0,8))} · ${fmt(t.samples/t.rate)} · 授权 ${t.allowed.length} 段</summary>`+
      t.allowed.map(a=>esc(label(draft.visuals.find(v=>v.version===a.version)))+' ('+esc(a.version.slice(0,8))+')').join('、')+'</details>').join('')+
    (value.originals?'<p>请确认所有画面均为获授权的同商品独立拍摄原片，无已知复制、派生或同源拆分。无法确认请返回调整。</p>':'')+
    btn('confirm',value.originals?'确认原片并提交':'确认提交','primary'))
}
async function submit(retry){
  if(!retry&&legacyAudio()) return tip(clearAudio)
  const value=retry?pending():preview
  if(!value) throw Error('stale')
  try { sessionStorage.setItem(pendingKey(),JSON.stringify(value)) } catch {throw Error('storage')}
  pop.close()
  let receipt
  try {
    receipt=await api('batches/submit',value)
  } catch(e) {
    if(['stale','invalid','busy','conflict','closed','duplicate_visual'].includes(e.message)){
      sessionStorage.removeItem(pendingKey())
      if(e.message==='busy') await jobs()
    } else if(auth && e.message!=='obsolete') {
      screen='jobs'
      header()
      app.innerHTML=`<div class="jobs">${unconfirmed()}</div>`
    }
    throw e
  }
  // A known receipt stays visible even when the next status query fails.
  selectedJob=receipt.batch
  sessionStorage.removeItem(pendingKey())
  if(value.draft===draft?.id) release()
  screen='jobs'
  header()
  app.innerHTML='<section class="jobs job"><h2>已受理 · 目标 '+receipt.count+' 条</h2><p class="summary">等待核对最新排位和执行状态</p></section>'
  await jobs()
  tip('已核实受理回执 · 目标 '+receipt.count+' 条')
}
function unconfirmed(){
  return pending()?`<section class="job"><h2>提交待核对</h2><p class="summary">将使用原请求找回回执或完成提交，请勿重复新建。</p>${btn('retry','核对原提交')}</section>`:''
}
const states={QUEUED:'排队中',RUNNING:'执行中',CANCELLING:'取消中 · 等待停稳',VERIFY:'等待安全核验',
  COMPLETE:'测试完成',FAILED:'测试失败',CANCELLED:'已取消',PARTIAL:'部分完成',WAITING:'等待中',READY:'待核验',
  VERIFIED:'测试通过',REVIEW:'待复查',BOOT_CANCELLED:'开机取消',ISOLATED:'已隔离',
  PENDING:'未开始',ACTIVE:'进行中',RETRY:'等待重试',DONE:'已结束',REVOKED:'执行权已撤销'}
const waits={earlier_batch:'前方任务尚未结单',retry:'等待重试',resource:'执行资源占用中',verification:'正在核验结果与资源',
  stopping:'取消请求已受理，尚未确认停稳',mode:'系统暂停执行',none:''}
const stageNames={analysis:'分析',music:'配乐',render:'渲染'}
function stageView(name,stage){
  if(!stage) return ''
  const {state,progress}=stage
  const measured=state==='ACTIVE'&&Number.isInteger(progress)&&progress>=0&&progress<100
  const show=measured||(state==='DONE'&&progress===100)
  return `<div><span class="muted">${name} · ${states[state]||'待核对'}${show?' '+progress+'%':''}</span>${
    show?`<progress aria-label="${name}" max="100" value="${progress}"></progress>`:''}</div>`
}
function targetState(batch,t){
  if(t.state!=='WAITING') return states[t.state]
  if(batch==='CANCELLING'||batch==='VERIFY'||batch==='QUEUED') return states[batch]
  if(Object.values(t.stages).some(s=>s.state==='RETRY')) return states.RETRY
  if(t.stages.render?.state==='ACTIVE') return '渲染中'
  if(t.stages.render?.state==='PENDING'&&t.stages.music?.state==='ACTIVE') return '等待渲染'
  if(t.stages.analysis?.state==='ACTIVE') return '等待分析完成'
  return states.WAITING
}
let films=[], flight
const notices=new Map()
const verbs={AVAILABLE:'可下载',INTENT:'已确认，尚未开始',ACTIVE:'正在传输',SENT:'待确认，请核对保存结果',UNCERTAIN:'结果待核对',
  ABORTED:'上次传输已中断，可重新确认',SETTLED:'已完成交付，无法再次下载',EXPIRED:'已过期，无法下载'}
const sizeText=f=>(f.bytes/1048576).toFixed(2)+' MiB'
function filmCard(f){
  if(!f) return '<p class="muted">尚未发布或暂时无法核对交付状态</p>'
  const message=notices.get(f.film)
  const pending=f.operation&&f.state==='SENT'
  const can=f.available&&['AVAILABLE','ABORTED'].includes(f.state)&&!message?.unknown
  return `<div class="film"><div><strong>${verbs[f.state]||'正在核对'}</strong>
    <div class="muted">MP4 · ${sizeText(f)} · 到期 ${esc(new Date(f.expires).toLocaleString())}
    ${f.operation?' · 操作 '+esc(f.operation.slice(0,8)):''}</div>
    ${message&&f.state!=='EXPIRED'&&(!f.operation||message.operation===f.operation)?'<p role="status">'+esc(message.text)+'</p>':''}</div>
    <div class="flex">${can?btn('film','下载 MP4','primary',f.film):''}
    ${pending?btn('recheckFilm','重选已保存文件核验','primary',f.film):''}
    ${f.operation&&['INTENT','SENT'].includes(f.state)?btn('voidFilm',pending?'放弃本次确认':'撤销意图','soft',f.film):''}
    ${f.operation||message?.unknown?btn('queryFilm','核对操作','soft',f.film):''}</div></div>`
}
const mp4Type=[{description:'MP4',accept:{'video/mp4':['.mp4']}}]
function askFilm(f){
  if(!f?.available||flight) return
  popup('确认下载 MP4？',`<p>第 ${f.number} 条 · ${sizeText(f)} · 到期 ${esc(new Date(f.expires).toLocaleString())}</p>
    <p>保存并核验成功后，服务器会安排删除，无法再次下载。请确认保存位置和可用空间。</p>
    <p class="muted">请选择新文件名。如确认中断，请先核对原操作。</p>
    <div class="flex">${btn('close','取消')}
    ${window.showSaveFilePicker?btn('chooseFilm','选择位置并保存','primary',f.film):'当前浏览器不支持文件保存核验，请更换浏览器。'}</div>`)
}
async function checkFilm(f,cancel=false){
  const marker=notices.get(f.film)
  const operation=f.operation||marker?.operation
  if(!operation)return
  const data={film:f.film,operation}
  const reply=await api('films/status',data)
  if(cancel&&['INTENT','SENT'].includes(reply.state))await api('films/cancel',data)
  notices.delete(f.film)
  await jobs()
}
const showProgress=t=>{if($('progress'))$('progress').textContent=t}
function selectSaved(){
  return new Promise((resolve,reject)=>{
    const input=document.createElement('input')
    input.type='file'
    input.accept='video/mp4,.mp4'
    input.oncancel=()=>reject(new DOMException('cancel','AbortError'))
    input.onchange=()=>input.files.length===1?resolve(input.files[0]):reject(Error('mismatch'))
    input.click()
  })
}
function savedMark(step,film,operation,bytes){
  // Optional local diagnostics. Keep tokens, paths, proofs and challenge seeds out of timings.
  try { performance.mark('saved-mp4-v1.'+step,{detail:{film,operation,bytes}}) } catch {}
}
async function readback(handle,challenge,stamp,film,operation){
  const {block,seed,length}=challenge
  const file=handle instanceof File?handle:await handle.getFile()
  if(file.size!==length||block!==262144||!/^[a-f0-9]{64}$/.test(seed))throw Error('mismatch')
  savedMark('reopened',film,operation,file.size)
  let chain=Uint8Array.from(seed.match(/../g),s=>parseInt(s,16))
  for(let pos=0;pos<file.size;pos+=block){
    stamp()
    const piece=new Uint8Array(await file.slice(pos,pos+block).arrayBuffer())
    if(piece.length!==Math.min(block,file.size-pos))throw Error('mismatch')
    const joined=new Uint8Array(32+piece.length)
    joined.set(chain);joined.set(piece,32)
    chain=new Uint8Array(await crypto.subtle.digest('SHA-256',joined))
  }
  stamp()
  savedMark('readback',film,operation,file.size)
  return Array.from(chain,b=>b.toString(16).padStart(2,'0')).join('')
}
async function saveFilm(f,recheck=false){
  if(!f||flight||!Number.isSafeInteger(f.bytes)||f.bytes<=0)return
  if(recheck?f.state!=='SENT'||!f.operation:!f.available)return
  const film=f.film, operation=recheck?f.operation:crypto.randomUUID(), data={film,operation}
  const epoch=generation, controller=new AbortController()
  const stamp=()=>{if(generation!==epoch||controller.signal.aborted)throw Error('obsolete')}
  let handle,stream,closed=false,received=0,started=recheck,submitted=false,verified=false
  flight=controller
  try{
    if(recheck){
      handle=await selectSaved()
    }else{
      handle=await window.showSaveFilePicker({suggestedName:'Studio-'+operation+'.mp4',types:mp4Type})
      stamp()
      if((await handle.getFile()).size)throw Error('exists')
      stream=await handle.createWritable({mode:'exclusive'})
    }
    stamp()
    pop.close()
    popup('保存 MP4','<p id="progress" role="status">核对下载资格…</p>'+btn('abortFilm','停止本次操作'))
    if(!recheck){
      started=true
      const intent=await api('films/intent',{...data,confirm:'after_verified_save'})
      stamp()
      if(intent.state!=='INTENT')throw Error('state')
      const res=await fetch('/v2/films/file',{method:'POST',mode:'same-origin',credentials:'same-origin',cache:'no-store',
        redirect:'error',signal:AbortSignal.any([controller.signal,AbortSignal.timeout(300000)]),
        headers:{'X-Film':film,'X-Operation':operation,'X-CSRF-Token':auth.csrf}})
      if(res.status!==200||res.redirected||res.headers.has('Content-Encoding')||res.headers.has('Content-Range')||
         res.headers.get('Content-Type')!=='video/mp4'||res.headers.get('Content-Length')!==String(f.bytes))throw Error('state')
      const reader=res.body.getReader()
      for(;;){
        const {done,value}=await reader.read()
        stamp()
        if(done)break
        received+=value.byteLength
        if(received>f.bytes)throw Error('overflow')
        await stream.write(value)
        showProgress('正在传输 · '+received+' / '+f.bytes+' 字节')
      }
      if(received!==f.bytes)throw Error('partial')
    }
    stamp()
    const challenge=await api('films/proof',data)
    stamp()
    if(challenge.length!==f.bytes)throw Error('mismatch')
    if(stream){
      if((await handle.getFile()).size)throw Error('exists')
      await stream.close()
      closed=true
      savedMark('closed',film,operation,received)
    }
    showProgress('正在核验本地文件…')
    const proof=await readback(handle,challenge,stamp,film,operation)
    verified=true
    showProgress('文件已保存，正在核对…')
    submitted=true
    const reply=await api('films/receipt',{...data,version:challenge.version,length:String(f.bytes),closed:'reopened',proof})
    if(reply.state!=='SETTLED')throw Error('state')
    savedMark('settled',film,operation,f.bytes)
    if(epoch===generation)notices.set(film,{text:'已保存并确认，无法再次下载。',operation})
  }catch(e){
    controller.abort()
    if(stream&&!closed)await stream.abort().catch(()=>{})
    if(epoch!==generation)return
    if(!started||recheck&&!handle){
      if(e.name!=='AbortError')tip('无法写入或打开该位置，请使用新的文件名。')
      return
    }
    let text=closed||verified?'文件已写入，保存结果待核对。':'本地保存未完成，正在核对。'
    notices.set(film,{text,operation,unknown:true})
    try{
      let {state}=await api('films/status',data)
      if(!submitted&&!recheck&&['INTENT','SENT'].includes(state)&&!closed)
        state=(await api('films/cancel',data)).state
      if(state==='SETTLED')text='已完成交付，请核对本地文件。'
      else if(['VOID','ABORTED'].includes(state))text='保存未完成。未到期时可重新选择位置。'
      else if(state==='SENT')text='待确认。请重选保存的原文件核验，或放弃本次确认。'
      else text='本次操作仍待核对，请刷新查回。'
      notices.set(film,{text,operation})
    }catch{if(epoch!==generation)return}
  }finally{
    if(flight===controller)flight=undefined
    if(epoch===generation)pop.close()
  }
  if(epoch===generation)await jobs()
}

function detail(b,s){
  const finished=s.targets.filter(t=>t.state==='VERIFIED').length
  const failures=Object.entries(stageNames).map(([key,label])=>{
    const count=s.targets.filter(t=>t.stages[key]?.state==='FAILED').length
    return count?label+'失败 '+count+' 条':''
  }).filter(Boolean)
  return `<section class="job"><div class="line"><h2>${title(b.title)} · ${batchNo(b)}</h2><span class="textbtn">${states[s.state]}${s.position?' · 当前排位 '+s.position:''}</span></div>
    ${s.input_error?'<p role="alert">'+esc(s.input_error==='duplicate_visual'?'这批视频中有相同内容，请去重后重新提交。':reasons.duplicate_capture)+'</p>':''}
    ${steps(b)}${queue(b)}<small>等待计至首次领取，处理计至结单 · 更新于 ${stamp(b.checked)}</small>
    <p class="summary">目标 ${b.count} 条 · 测试通过 ${finished} / ${b.count}　${waits[s.waiting]||''}${failures.length?' · '+failures.join('、'):''}</p>
    ${s.targets.map(t=>{
      const failed=Object.keys(stageNames).filter(k=>t.stages[k]?.state==='FAILED')
      return `<div class="result"><div class="line"><strong>第 ${t.number} 条</strong><span>
        ${targetState(s.state,t)}${failed.length?' · '+failed.map(k=>stageNames[k]).join('、')+'失败':''}</span></div>
        <div class="barline">${Object.entries(stageNames).map(([k,n])=>stageView(n,t.stages[k])).join('')}</div>${filmCard(films.find(f=>f.number===t.number))}
        ${shelf.outputs.filter(o=>o.batch===b.batch&&o.ordinal===t.number).map(o=>playButton(o)+btn('effect','反馈剪辑效果','link',o.film)).join('')}</div>`
    }).join('')}</section>`
}
async function jobs(quiet=false){
  const mode=await syncShelf()
  const list=shelf.batches
  const item=list.find(b=>b.batch===selectedJob)||list[0]
  const s=item?await api('batches/status',{batch:item.batch}):null
  if(s&&s.state!==item.state&&!quiet)return jobs(true)
  films=[]
  if(s&&s.targets.some(t=>t.state==='VERIFIED')){
    try{films=(await api('films/list',{batch:item.batch})).films}catch(e){if(e.message==='obsolete') throw e}
  }
  if(!quiet){stopAudio();window.scrollTo(0,0);delete app.dataset.receipt}
  screen='jobs'
  header()
  const html=`<div class="jobs"><div class="line intro"><h1>我的任务</h1><div class="flex">
    ${btn('refresh','刷新')}${btn('work','返回创作','soft','',''+(mode==='NORMAL'?'':'disabled'))}</div></div>
    ${unconfirmed()}<div class="line"><p class="muted">${restricted?'受限联调 · 仅本人可下载已通过复核的联调成片':staff?'仅本人可下载已通过复核的成片':'隔离测试 · 仅本人可下载已通过复核的测试成片'}</p>
    ${s&&['QUEUED','RUNNING'].includes(s.state)?btn('cancel','取消任务','soft',s.batch):''}</div>
    ${s?detail(item,s):'<section class="job">暂无受理记录</section>'}
    ${list.length>1?`<section><h2>全部任务</h2>${list.map(b=>'<div class="row">'+card(b)+'</div>').join('')}</section>`:''}</div>`
  if(!quiet||app.dataset.receipt!==JSON.stringify([item,s,films,list,!!pending(),mode])){
    const focus=document.activeElement.dataset.act
    dropTiles()
    app.innerHTML=html
    app.dataset.receipt=JSON.stringify([item,s,films,list,!!pending(),mode])
    if(quiet&&focus==='cancel') app.querySelector('[data-act="cancel"]')?.focus({preventScroll:true})
  }
}
function assign(ids,assets,on){
  for(const v of draft.voices.filter(x=>ids.includes(x.version)))
    for(const k of assets) if(on) v.allowed.add(k); else v.allowed.delete(k)
  dirty()
  tracks()
  gallery()
}
function change(n){
  draft.copies=Math.max(1,Math.min(20,Math.round(Number(n))||1))
  dirty()
  settings()
}
function choose(items,op,message,submitLabel){
  popup(message,form(op,`<div class="options">${items.map(v=>
    `<label><input name="item" type="checkbox" value="${v.version}" ${op==='group'&&current()?.allowed.has(v.version)?'checked':''}> ${esc(label(v))}</label>`).join('')}</div>`,submitLabel))
}
function manage(aux){
  const files=aux?draft.others:draft.visuals
  popup(aux?'辅助音轨':'管理画面', (aux&&!auxiliaryEnabled?`<p>${clearAudio}</p>`:aux?`<p>不计入旁白和目标数量，仅支持纯音频。</p><div class="line">${['REFERENCE','BGM','SFX'].map(k=>btn('addAux','添加'+roles[k],'soft',k)).join('')}</div>`:'')+
    `<div class="options">${files.map(v=>`<div class="line"><span class="long">${roles[v.role]} · ${esc(label(v))}</span>
      ${!aux&&local.has(v.version)?btn('peek','预览','textbtn',v.version):''}${audioBlocked(v.role)?'':btn('replace','替换','textbtn',v.version)}${icon('remove','trash','移除',v.version)}</div>`).join('')}</div>`)
}
async function handleForm(op,data){
  const values=Object.fromEntries(data)
  if(['feedback','film','moment','reply','announce'].includes(op)){
    const {key:request,item}=pop.querySelector('form').dataset
    const body=values.body.trim()
    const params={request,body}
    if(!body||[...body].length>500){pop.querySelector('.problem').textContent='请填写 1–500 字具体说明。';return}
    if(op==='reply')params.ticket=item
    else if(op==='announce')params.title=values.title.trim()
    else {
      params.categories=data.getAll('category').join('|')
      if(!params.categories){pop.querySelector('.problem').textContent='请先选择问题分类。';return}
      if(op==='film'||op==='moment'){
        const {batch,target,film,generation}=JSON.parse(pop.querySelector('form').dataset.binding)
        if(item!==film)throw Error('stale')
        if(op==='moment')params.position_ms=values.position_ms
        Object.assign(params,{batch,target,film,generation})
      }
    }
    await api('desk/'+op,params)
    pop.close()
    if(screen==='jobs')await jobs()
    else await visit(screen)
    tip(op==='reply'?'已回复':op==='announce'?'公告已发布':'已提交，可在个人中心查看')
    return
  }
  if(op==='register'){
    const {display,...credentials}=values
    await api('auth/register',credentials)
    const session=await api('auth/login',credentials)
    tabs.postMessage('change')
    await resumeSession(session)
    if(display.trim()){
      await api('auth/profile',{display:display.trim()},'PATCH')
      auth=await api('auth/me')
      await visit('home')
    }
    return
  }
  if(op==='login'){
    const session=await api('auth/login',values)
    tabs.postMessage('change')
    return resumeSession(session)
  }
  if(op==='rename'){
    await api('auth/profile',values,'PATCH')
    auth=await api('auth/me')
    if(['me','home'].includes(screen))await visit(screen);else header()
  }
  if(op==='password'){
    await api('auth/password',values)
    tabs.postMessage('change')
    return login(false,'密码已修改，请重新登录。')
  }
  if(['new','title'].includes(op)){
    const id=op==='new'||!draft.id?(await api('drafts/create',{})).draft:draft.id
    await api('drafts/edit',{draft:id,...values})
    await openDraft(id,op==='title')
  }
  if(['batch','group'].includes(op)){
    const ids=data.getAll('item')
    if(!ids.length){pop.querySelector('.problem').textContent='请至少选择一项。';return}
    if(op==='batch') assign(ids,visible().map(v=>v.version),true)
    else {
      draft.filter=draft.groups.push(ids)
      dirty()
      gallery()
    }
  }
  pop.close()
  tip('已更新')
}
async function click(act,id){
  if(['home','me','library','news','mail','admin','ops','users'].includes(act)){
    await visit(act)
    if(id&&act==='news')$('notice-'+id)?.scrollIntoView({block:'center'})
    return
  }
  if(act==='infilter'){filterInbox=id;return visit('mail')}
  if(act==='watch'){stopAudio();return watch(pop,popup,shelf.outputs,id,auth.csrf)}
  if(act==='unpin'){
    const form=pop.querySelector('form')
    form.dataset.op='film'
    form.dataset.key=crypto.randomUUID()
    form.querySelector('small').textContent='整条反馈'
    form.querySelector('textarea').focus()
    return
  }
  if(act==='mark'||act==='feedback'||act==='effect'){
    const point=act==='mark'?mark():null
    if(act==='mark'&&!point)return
    const f=point?.item||act==='effect'&&shelf.outputs.find(o=>o.film===id)
    if(act==='effect'&&!f)throw Error('stale')
    popup(f?'反馈剪辑效果':'工作台整体反馈',feedback(f,point?.ms))
    if(f){
      const {batch,target,film,generation}=f
      const form=pop.querySelector('form')
      form.dataset.binding=JSON.stringify({batch,target,film,generation})
      form.querySelector('input[type=checkbox]').focus()
    }
    return
  }
  if(act==='answer')return popup('回复反馈',reply(inbox.tickets.find(t=>t.ticket===id)))
  if(act==='announce')return popup('发布公告',bulletin())
  if(act==='withdraw')return popup('确认撤下公告？',btn('removeNotice','确认撤下','primary',id))
  if(act==='removeNotice'){await api('desk/withdraw',{notice:id});return visit('ops')}
  if(act==='lookup'){
    await api('desk/read',{message:'reply-'+id})
    await visit('me')
    $('ticket-'+id)?.scrollIntoView({block:'center'})
    return
  }
  if(act==='read'){await api('desk/read',{message:id});return visit('news')}
  if(act==='schedule')return popup('服务时间','<p>北京时间 · 计划安排</p><p>09:00–12:00　维护与优化<br>13:30–18:00　开放使用<br>18:00–18:30　整理反馈</p><small>实际接单以服务状态为准。</small>')
  if(act==='copyRules')return popup('应用至全部旁白？',`<p>用当前旁白的 ${current().allowed.size} 段授权替换另外 ${draft.voices.length-1} 条旁白的全部选择，包括筛选范围外的素材。</p>`+btn('copyConfirmed','确认覆盖','primary'))
  if(act==='copyConfirmed'){
    for(const v of draft.voices)v.allowed=new Set(current().allowed)
    pop.close();dirty();tracks();return gallery()
  }
  if(act==='peek'){
    const item=local.get(id),v=draft.visuals.find(a=>a.version===id)
    if(!item||!v)return
    dropReview()
    if(item.blob)reviewURL=URL.createObjectURL(item.blob)
    return popup(esc(label(v)),['mp4','mov'].includes(v.suffix)?`<video class="reviewMedia" controls preload="metadata" src="${reviewURL}"></video>`:`<img class="reviewMedia" src="${item.url}" alt="">`)
  }
  if(act==='pickgroup'){draft.match=id;return gallery()}

  if(act==='film')return askFilm(films.find(f=>f.film===id))
  if(act==='queryFilm'||act==='voidFilm')return checkFilm(films.find(f=>f.film===id),act==='voidFilm')
  if(act==='chooseFilm'||act==='recheckFilm')return saveFilm(films.find(f=>f.film===id),act==='recheckFilm')
  if(act==='theme') return theme(true)
  if(act==='close'){dismiss();return pop.close()}
  if(act==='help') return popup('使用帮助',`<p>选择旁白和画面，勾选授权范围。多条旁白可共用素材组，批量指定后仍可逐条排除。分组和选择需保存授权或提交核对后才会写入草稿。</p>
    <p>旁白最长 60 秒，支持 WAV、MP3、FLAC。画面支持 MP4、MOV、PNG、JPG。上传中断后，打开原草稿并重新选择原文件。闲置草稿 12 小时后到期。</p>
    <p>${restricted?'当前为受限联调。仅本人可申请下载通过复核的联调成片。':staff?'仅本人可申请下载通过复核的可用成片。':'当前为隔离测试。仅本人可申请下载通过复核的可用测试成片。'}</p>`)
  if(act==='signup'||act==='signin') return login(!restricted&&act==='signup')
  if(act==='profile') return showProfile()
  if(act==='logout'){
    await api('auth/logout',{})
    tabs.postMessage('change')
    return login()
  }
  if(act==='changePassword') return popup('修改密码',form('password',field('current','当前密码','','password')+field('replacement','新密码','','password'),'修改后重新登录'))
  if(act==='refresh') return screen==='jobs'?jobs():refresh()
  if(act==='work'){
    stopAudio()
    if(await syncShelf()!=='NORMAL') return
    if(draft&&(!draft.id||shelf.drafts.some(d=>d.draft===draft.id))){screen='work';header();draw();return}
    return openDraft(shelf.drafts[0]?.draft)
  }
  if(act==='jobs'||act==='job'){selectedJob=id;return jobs()}
  if(act==='retry') return submit(true)
  if(act==='cancel'){
    if(cancelKey?.batch!==id) cancelKey={batch:id,request:crypto.randomUUID()}
    return popup('取消该批任务？','<p>已登记的有效结果按原期限保留。剩余执行将停止，收到取消请求后仍需等待系统确认停稳。</p>'+btn('stop','确认取消','primary'))
  }
  if(act==='stop'){
    pop.close()
    await api('batches/cancel',cancelKey)
    return jobs()
  }
  if(act==='new'&&draft?.dirty&&!confirm('尚有未保存的授权，仍要新建？'))return
  if(act==='title'||act==='new') return popup(act==='new'?'新建草稿':'编辑草稿名称',
    (act==='new'?'<p>保留原草稿。未保存的选择不会写入原草稿。</p>':'')+
    form(act,field('title','草稿名称',act==='new'?'未命名剪辑':draft.title||'未命名剪辑','text',120),'保存'))
  if(act==='drafts'){
    await syncShelf()
    return popup('我的草稿','<p>切换前请保存授权。草稿按最近活动排列。</p>'+(shelf.drafts.map((d,i)=>btn('open',`${i+1}　${title(d.title)}`,'choice',d.draft)).join('')||'暂无可用草稿'))
  }
  if(act==='open'){if(draft?.dirty&&id!==draft.id&&!confirm('当前未保存的授权会丢失，切换草稿？'))return;pop.close();return openDraft(id,id===draft?.id)}
  const v=draft&&allFiles().find(a=>a.version===id)
  if(act==='dismiss'){
    draft.issues=draft.issues.filter(item=>item.id!==id)
    const row=$('issue-'+id),list=row.parentElement
    row.remove()
    if(!list.children.length) list.remove()
    return
  }
  if(act==='reselect'){
    const item=draft.issues.find(i=>i.id===id)
    if(item?.area==='preview') return pick(null,{restore:allFiles(),issue:id})
    if(item&&!item.resume) return pick(item.role,{old:item.target,issue:id})
    return
  }
  if(act==='voice') return pick('NARRATION')
  if(act==='visual') return pick('VISUAL')
  if(act==='aux'||act==='manage') return manage(act==='aux')
  if(act==='addAux'){if(!auxiliaryEnabled) return tip(audioNotice);pop.close();return pick(id)}
  if(act==='restore') return pick(null,{restore:allFiles()})
  if(act==='resume'){
    const resume=draft.pending.find(a=>a.version===id)
    return pick(resume.role,{resume})
  }
  if(act==='replace'){pop.close();return pick(v.role,{old:id})}
  if(act==='remove'||act==='drop') return popup(act==='remove'?'从草稿移除？':'取消上传？',
    `<p>${v?esc(label(v))+' · 关联授权将一并移除。':'未完成的上传将无法再续传。'}</p>`+btn(act==='remove'?'delete':'discard','确认','primary',id))
  if(act==='delete'||act==='discard'){
    pop.close()
    if(act==='delete') await api('drafts/remove',{draft:draft.id,versions:[id]})
    else await api('drafts/cancel',{draft:draft.id,upload:id})
    forget(id)
    draft.issues=draft.issues.filter(item=>item.target!==id)
    return openDraft(draft.id,true)
  }
  if(act==='play'){
    const p=player(v)
    if(p.paused) await p.play();else p.pause()
    return
  }
  if(act==='group') return choose(draft.visuals,'group','新建素材组','建立分组')
  if(act==='ungroup'){draft.groups.splice(draft.filter-1,1);draft.filter=0;dirty();return gallery()}
  if(act==='batch') return choose(draft.voices,'batch',`追加授权当前 ${visible().length} 段画面`,'指定给所选旁白')
  if(act==='filter'){draft.filter=Number(id);draft.match='';return gallery()}
  if(act==='focus'){
    draft.focus=id;draft.match=''
    tracks()
    gallery()
    $('tracks').querySelector('.active .scope')?.focus({preventScroll:true})
    return
  }
  if(act==='toggle'||act==='all'){
    const ids=act==='all'?visible().map(a=>a.version):[id]
    assign([draft.focus],ids,!ids.every(k=>current().allowed.has(k)))
    if(act==='toggle') document.querySelector('.tile[data-id="'+id+'"]')?.focus({preventScroll:true})
  }
  if(act==='plus'||act==='minus') return change(count()+(act==='plus'?1:-1))
  if(act==='save'){await save();return tip('授权已保存')}
  if(act==='review') return review()
  if(act==='confirm') return submit(false)
}

function hideFallback(e){
  const el=e.target
  if(el.matches?.('.tile img,.tile video[src]')) el.previousElementSibling.hidden=true
  if(el.matches?.('.tile video[src]')&&el.videoWidth&&el.videoHeight){
    const tile=el.closest('.tile'), w=el.videoWidth, h=el.videoHeight
    const note=w*16!==h*9?'非 9:16，请核对画幅':w<720?'低清，放大可能模糊':''
    const info=w+' × '+h+(note?' · '+note:'')
    tile.querySelector('.time').textContent=note||'视频'
    tile.title=tile.querySelector('em').textContent+' · 浏览器预览 '+info+'。剪辑资格以服务端复核为准。'
    tile.setAttribute('aria-label',tile.title)
  }
}
document.addEventListener('load',hideFallback,true)
document.addEventListener('loadeddata',hideFallback,true)
document.addEventListener('click',e=>{
  const b=e.target.closest('button[data-act]')
  if(!b) return
  e.preventDefault()
  if(b.dataset.act==='abortFilm'){flight?.abort();return}
  run(()=>click(b.dataset.act,b.dataset.id))
})
document.addEventListener('submit',e=>{
  e.preventDefault()
  run(()=>handleForm(e.target.dataset.op,new FormData(e.target)))
})
document.addEventListener('input',e=>{
  if(e.target.dataset.voice){
    const v=draft.voices.find(a=>a.version===e.target.dataset.voice)
    player(v).currentTime=Number(e.target.value)
    clock()
  }
})
document.addEventListener('change',e=>{
  if(e.target===picker) run(()=>upload([...picker.files]))
  if(e.target.id==='count') change(e.target.value)
})
window.addEventListener('pagehide',clearSession)
window.addEventListener('pageshow',e=>{if(e.persisted) run(start)})
window.addEventListener('offline',()=>warn(reasons.network))
window.addEventListener('online',()=>warn('连接已恢复，请刷新核对。'))
tabs.onmessage=()=>{if(auth) login(false,'登录状态已更改，请重新登录。')}
pop.addEventListener('close',()=>{if(!pop.open){dropReview();dismiss();pop.replaceChildren()}})
document.body.classList.toggle('dark',localStorage.getItem('studio-theme')==='night')
theme()
run(start)
