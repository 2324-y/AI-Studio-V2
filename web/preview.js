import {button,esc} from './portal.js'
import {batchNo} from './tasks.js'

export function formatTime(ms){
 const two=n=>String(Math.floor(n)).padStart(2,'0')
 return two(ms/60000)+':'+two(ms/1000%60)+'.'+String(ms%1000).padStart(3,'0')
}
export const available=f=>!f.expired&&!f.saved
export const playButton=f=>available(f)?button('watch','预览','outline mini',f.film):''

let live
export function dismiss(){
 const old=live
 live=null
 if(!old)return
 old.controller.abort()
 old.video.pause()
 old.video.removeAttribute('src')
 old.video.load()
 if(old.url)URL.revokeObjectURL(old.url)
}
export function mark(){
 const s=live
 if(!s?.frames||s.video.seeking||s.video.readyState<2)return
 s.video.pause()
 const point={item:s.item,ms:s.position()}
 dismiss()
 return point
}
export function watch(pop,popup,items,id,csrf){
 dismiss()
 const item=items.find(f=>f.film===id&&available(f))
 if(!item)throw Error('stale')
 const {batch,target,film,generation}=item
 const group=items.filter(f=>f.batch===batch&&available(f)),i=group.indexOf(item)
 const step=(delta,text)=>button('watch',text,'outline mini',group[(i+delta+group.length)%group.length].film)
 popup('成片预览',`<section class="viewFilm">
 <div class="between"><b>${batchNo(item)} · 成片 ${item.ordinal} · 版本 ${generation}</b>
 <small>仅预览 · 不消耗下载资格</small></div>
 <div class="filmTitle">${esc(item.title||'未命名剪辑')} · 第 ${item.ordinal} 条</div>
 <div class="screenFilm"><video controls playsinline preload="auto" aria-label="成片预览"></video>
 <div role="status">正在生成有声预览…</div></div>
 <div class="between wrap"><output>00:00.000</output><div class="flex">
 ${group.length>1?step(-1,'上一条')+step(1,'下一条'):''}
 ${button('mark','反馈此刻','solid',film,'disabled')}</div></div></section>`)
 const video=pop.querySelector('video'),status=pop.querySelector('[role=status]')
 const controller=new AbortController()
 const s=live={controller,video,item}
 const pin=pop.querySelector('[data-act=mark]')
 function fail(text){
   if(s!==live)return
   dismiss()
   pin.disabled=true
   status.hidden=false
   status.innerHTML=text+' '+button('watch','重试','outline mini',film)
 }
 function clock(){
   if(s!==live||!s.frames)return
   pin.disabled=video.seeking||video.readyState<2
   pop.querySelector('output').value=formatTime(s.position())+' / '+formatTime(s.end)
 }
 for(const name of ['timeupdate','seeking','seeked','pause','ended','loadeddata'])video.addEventListener(name,clock)
 video.addEventListener('loadeddata',()=>{status.hidden=true})
 video.addEventListener('error',()=>fail('无法播放此预览，请重试或直接下载。'))
 const timer=setTimeout(()=>{controller.abort();fail('请求超时。')},39000)
 async function receive(){
   const r=await fetch('/v2/preview/open',{method:'POST',mode:'same-origin',credentials:'same-origin',
     cache:'no-store',signal:controller.signal,redirect:'error',headers:{'X-CSRF-Token':csrf,'Content-Type':'application/json'},
     body:JSON.stringify({batch,target,film,generation})})
   if(!r.ok)return fail(({401:'登录已失效，请重新登录。',403:'当前成片不可预览，请刷新核对交付状态。',409:'正在处理上一条预览，请稍后重试。',
     410:'成片已过期。',413:'超出在线预览限制，请使用下载 MP4。'})[r.status]||'暂时无法预览，请重试或直接下载。')
   const frames=Number(r.headers.get('X-Display-Frames')),size=Number(r.headers.get('Content-Length'))
   if(!Number.isInteger(frames)||frames<1||frames>1800||size<=0||size>12582912)throw Error()
   const blob=await r.blob()
   if(s!==live||!pop.open||!video.isConnected)return
   if(blob.type!=='video/mp4'||blob.size!==size)throw Error()
   s.frames=frames
   s.end=Math.ceil(1000*frames/30)
   s.position=()=>Math.min(s.end-1,Math.max(0,Math.floor(video.currentTime*1000)))
   video.src=s.url=URL.createObjectURL(blob)
 }
 receive().catch(()=>fail('加载中断，请检查连接。')).finally(()=>clearTimeout(timer))
}
