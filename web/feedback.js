import {button,empty,esc,quick,titlebar} from './portal.js'
import {formatTime} from './preview.js'
import {batchNo,stamp,status} from './tasks.js'
const office=['操作体验','上传与下载','速度与稳定性','账号','功能建议','其他']
const effect=['画面重复','画质不清','镜头选择','节奏','转场','字幕内容','字幕同步','音乐','音效','其他']
function noteForm(op,label,extra='',id=''){
 return `<form class="popup" data-op="${op}" data-key="${crypto.randomUUID()}" data-item="${id}">${extra}
 <label>${label}<textarea name="body" rows="4" maxlength="500" required placeholder="请填写具体内容，最多 500 字"></textarea></label>
 <div class="problem" role="alert"></div><button class="solid">${op==='reply'?'发送回复':op==='announce'?'发布公告':'提交反馈'}</button></form>`
}
export function feedback(f,ms){
 const list=f?effect:office
 return noteForm(ms!==undefined?'moment':f?'film':'feedback','问题说明', (f?`<b>${batchNo(f)} · 成片 ${f.ordinal} · 版本 ${f.generation}</b><small>${ms===undefined?'整条反馈':`<input type="hidden" name="position_ms" value="${ms}">定位 ${formatTime(ms)} ${button('unpin','改为整片反馈','link',f.film)}`}</small>`:'')+
 `<fieldset><legend>${f?'剪辑问题 · 可多选':'问题分类'}</legend>${list.map(v=>`<label><input type="${f?'checkbox':'radio'}" name="category" value="${v}">${v==='其他'?'自定义问题':v}</label>`).join('')}</fieldset>`,f?.film||'')
}
export const reply=t=>noteForm('reply','回复内容',`<p class="plain">${esc(t.body)}</p>`,t.ticket)
export const bulletin=()=>noteForm('announce','公告内容','<label>公告标题<input name="title" maxlength="36" required></label>')
function tickets(data,admin=false,filter=''){
 const list=data.tickets.filter(t=>!filter||(filter==='pending'?!t.reply:filter==='done'?t.reply:filter==='film'?t.ordinal:!t.ordinal))
 return list.map(t=>`<article class="row" id="ticket-${t.ticket}"><div class="between wrap"><b>${t.ordinal?batchNo(t)+' · 成片 '+t.ordinal+' · 版本 '+t.generation+(t.position_ms==null?' · 整片':' · '+formatTime(t.position_ms)):'工作台整体反馈'}</b>
 <small>${stamp(t.created)}　${t.reply?'已回复':'待处理'}</small></div><div class="flex wrap">${t.categories.map(v=>'<span class="badge">'+esc(v)+'</span>').join('')}</div>
 <p class="plain">${esc(t.body)}</p>${t.reply?`<p class="answer plain">管理员回复　${esc(t.reply)}</p>`:admin?button('answer','回复','outline mini',t.ticket):''}</article>`).join('')||empty('暂无反馈')
}
export function profile(user,data){
 return titlebar('个人中心','个人资料与反馈记录')+`<div class="stack"><section class="area card between wrap"><div><h2>${esc(user.display)}</h2><small>登录账号　${esc(user.login)}</small></div>${button('profile','编辑资料')}</section>
 <section class="area card"><div class="between"><h2>我的反馈</h2>${button('feedback','工作台反馈','solid')}</div>${tickets(data)}</section></div>`
}
export function messages(data){
 return titlebar('消息中心','工作台公告、任务动态与反馈回复',button('refresh','刷新'))+
 '<section class="area card">'+(data.messages.map(m=>`<article class="row" id="${m.key}"><div class="between"><h3>${m.unread?'<span class="badge">未读</span> ':''}${m.batch?batchNo(m)+(m.ordinal?' · 成片 '+m.ordinal:'')+' '+status[m.state]:esc(m.title)}</h3><small>${stamp(m.at)}</small></div>
 <p class="plain">${esc(m.text||'')}</p><div class="flex">${m.ticket?button('lookup','查看回复','link',m.ticket):m.batch?button('job','查看任务','link',m.batch):''}${m.unread?button('read','标为已读','outline mini',m.key):''}</div></article>`).join('')||empty('暂时没有消息'))+'</section>'
}
export function management(page,data,filter,users,overview){
 if(page==='users')return titlebar('账号管理','仅显示授权的账号信息')+'<section class="card area">'+users.map(x=>`<div class="row between"><b>${esc(x.display)}</b><span>${esc(x.login)}　${esc(x.status||'')}</span></div>`).join('')+'</section>'
 if(page==='ops')return titlebar('运行与公告','运行状态只读，按 Core 实时模式接单。',button('announce','发布公告','solid'))+
 `<section class="area card"><div class="between"><h2>当前模式　${esc(data.mode)}</h2>${button('schedule','查看时间安排')}</div>${data.news.map(n=>`<article class="row"><div class="between"><b>${esc(n.title)}</b>${button('withdraw','撤下','outline mini',n.id)}</div><p class="plain">${esc(n.body)}</p></article>`).join('')||empty('暂无公告')}</section>`
 if(page==='mail')return titlebar('反馈收件箱','工作台与剪辑反馈 · 不含业务媒体',button('refresh','刷新'))+
 `<section class="area card"><div class="flex wrap">${[['','全部'],['pending','待处理'],['done','已回复'],['film','剪辑效果'],['desk','工作台']].map(([k,v])=>button('infilter',v,(filter===k?'solid':'outline')+' mini',k)).join('')}</div>${tickets(data,true,filter)}</section>`
 const stats=[['进行中批次',new Set(overview.tasks.map(t=>t.group)).size],['待处理',data.pending],['已回复',data.tickets.length-data.pending]]
 return titlebar('管理概览','当前模式 · '+esc(data.mode),button('refresh','刷新'))+
 `<div class="stack"><div class="cols3">${stats.map(([k,v])=>`<section class="area card"><small>${k}</small><h1>${v}</h1></section>`).join('')}</div>
 <section class="card area stack"><h2>管理工具</h2>${quick('mail','msg','反馈收件箱')}${quick('users','user','账号管理','blue')}${quick('ops','meg','运行与公告','teal')}</section>
 <section class="card area"><h2>问题分布</h2><p class="muted">${data.tickets.length} 条反馈，${Object.values(data.counts).reduce((s,n)=>s+n,0)} 个问题。多选分别计数。</p>${Object.entries(data.counts).map(([k,v])=>`<div class="row between">${esc(k)}<b>${v} 次</b></div>`).join('')}</section></div>`
}
