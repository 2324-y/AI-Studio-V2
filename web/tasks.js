import {button,esc} from './portal.js'
import {icon} from './art.js'
export const stamp=v=>new Date(v).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',timeZone:'Asia/Shanghai'})
export const batchNo=b=>'BL-'+String(b.number).padStart(5,'0')
export const status={QUEUED:'排队中',RUNNING:'处理中',CANCELLING:'停止中',VERIFY:'安全核验中',COMPLETE:'已完成',FAILED:'失败',PARTIAL:'部分完成',CANCELLED:'已取消',accepted:'已受理',published:'成片已生成'}
const span=(a,b)=>{
 const t=Math.floor((Date.parse(b)-Date.parse(a))/1000)
 return !Number.isFinite(t)||t<0?'正在更新':[Math.floor(t/60),t%60].map(n=>String(n).padStart(2,'0')).join(':')
}
export function queue(b){
 const ahead=b.ahead>0?'前方还有 <b class="accent">'+b.ahead+'</b> 个批次'+(b.active?'（含 '+b.active+' 个处理中）':'')+(b.finishing?' · '+b.finishing+' 个收尾中':''):'等待调度'
 const label=b.state==='QUEUED'?ahead:b.state==='CANCELLING'?'已受理取消，等待资源释放':status[b.state]+' · 已生成 '+b.published+' / '+b.count
 return `<div class="runinfo"><span>${label}</span><small>${b.started||b.closed?'等待':'已等待'} <b>${span(b.accepted,b.started||b.closed||b.checked)}</b>${b.started?'　处理用时 '+span(b.started,b.closed||b.checked):''}</small></div>`
}
export function card(b){
 return `<div class="between"><span class="symbol large">${icon('film')}</span><div class="grow"><div class="flex tight">
 <b class="text">${esc(b.title||'未命名剪辑')}</b><span class="badge ${b.state==='QUEUED'?'wait':b.state==='COMPLETE'?'green':''}">${status[b.state]}</span></div>
 <small class="text">${batchNo(b)}　·　${b.count} 条成片　·　${stamp(b.accepted)}　·　已生成 ${b.published} 条</small></div>
 ${button('job','查看详情','outline mini',b.batch)}</div>${queue(b)}`
}
export function steps(b){
 const active=b.closed?4:b.started?2:1
 return `<div class="steps">${['提交','排队','自动剪辑','成片质检','结单'].map((t,i)=>`<span class="${i===active||i===0?'on':''}"><b>${i+1}</b>${t}</span>`).join('<i></i>')}</div>`
}
