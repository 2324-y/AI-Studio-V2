import {icon,logo,art} from './art.js'
import {card,stamp} from './tasks.js'
import {recent} from './outputs.js'
export const staff=globalThis.document?.documentElement?.dataset?.service==='staff'
export const restricted=globalThis.document?.documentElement?.dataset?.service==='restricted'
export const esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
export const button=(act,text,c='outline',id='',extra='')=>`<button type="button" class="${c}" data-act="${act}" data-id="${esc(id)}" ${extra}>${text}</button>`
export const empty=text=>`<p class="blank">${text}</p>`
export const titlebar=(title,detail='',actions='')=>`<div class="intro between wrap"><div><h1>${title}</h1><p class="muted">${detail}</p></div>${actions}</div>`
const labels={home:'工作台首页',work:'AI 智能剪辑',jobs:'我的任务',library:'我的成果',me:'个人中心',news:'消息中心',admin:'管理概览',mail:'反馈收件箱',ops:'运行与公告',users:'账号管理',results:'成片详情'}
export function shell(user,view,shelf,inbox){
 const admin=user.role==='admin', unread=inbox?.messages?.filter(x=>x.unread).length||0
 function nav(key,i,total=0){
   return button(key,icon(i)+'<span class="nt">'+labels[key]+'</span>'+(total?`<span class="amt">${total}</span>`:''),'navitem'+(view===key?' here':''),'',`id="${key}" title="${labels[key]}" aria-label="${labels[key]}"`)
 }
 const top=document.getElementById('rail')
 top.innerHTML=logo+(admin?`<div class="sect">管理员</div>${nav('admin','grid')}${nav('mail','msg',inbox?.pending)}${nav('ops','meg')}${nav('users','user')}`:
 `<div class="sect">工作空间</div>${nav('home','home')}${nav('jobs','tasks',shelf?.batches?.filter(x=>!x.closed).length)}${nav('library','folder')}
 <div class="sect">创作工具</div>${nav('work','film')}
 <div class="sect">个人服务</div>${nav('news','bell',unread)}${nav('me','user')}`)+
 `<div class="grow"></div><div class="railbottom">${button('help',icon('help')+'<span class="nt">使用帮助</span>','navitem','','title="使用帮助"')}${button('logout',icon('exit')+'<span class="nt">退出登录</span>','navitem','','title="退出登录"')}</div>`
 document.getElementById('bar').innerHTML=`<div class="crumb"><span class="muted">${admin?'管理员':view==='work'?'创作工具':'工作空间'}</span>${icon('next')}${labels[view]}</div>
 <div class="actions">${button('schedule',(restricted?'受限联调 · ':staff?'办公工作台 · ':'本机隔离 · ')+esc(shelf?.mode||inbox?.mode||'核对中'),'mini outline')}<i class="sep"></i>
 ${button('theme',icon(document.body.classList.contains('dark')?'sun':'moon'),'icon','','id="theme" aria-label="切换明暗主题"')}
 ${admin?'':button('news',icon('bell'),'icon notice'+(unread?' unread':''),'','aria-label="查看消息"')}
 ${button('profile',esc([...user.display][0].toUpperCase()),'avatar','','id="profile" aria-label="账号菜单"')}</div>`
 document.body.classList.remove('signedOut')
}
export const quick=(act,i,label,color='')=>button(act,`<span class="symbol ${color}">${icon(i)}</span>${label}${icon('next')}`,'linebtn')
function head(t,a,s){return `<div class="between subhead"><h2>${t}</h2>${button(a,s+icon('next'),'link')}</div>`}
export function home(user,data,inbox){
 const b=data.batches.find(x=>!x.closed)||data.batches[0]
 const state=data.accepting?'开放接单':'暂停接单'
 const date=new Date().toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'long',timeZone:'Asia/Shanghai'})
 return titlebar('你好，'+esc(user.display),date,button('schedule',state+'　服务时间',data.accepting?'open':'open closed'))+
 `<div class="df"><section class="card hero"><img src="${art}" alt=""><h2>AI 智能剪辑</h2>
 <p>添加旁白和画面素材，自动生成单条或批量成片。</p>${button('work',icon('stars')+'进入剪辑','solid')}</section>
 <section class="card quick"><h2>快捷入口</h2>${quick('new','plus','新建空白剪辑','blue')}
 ${data.drafts.length?quick('work','pen','继续编辑草稿'):''}${quick('feedback','msg','工作台反馈','teal')}</section>
 <section class="card area">${head('任务进度','jobs','全部任务')}${b?card(b):empty('暂无任务，'+button('work','创建第一条剪辑','link'))}</section>
 <section class="card area noticeBox">${head('工作台公告','news','更多')}${inbox.news.slice(0,2).map(n=>button('news',icon('meg')+`<span class="text">${esc(n.title)}<small>${stamp(n.created)}</small></span>`,'announcement',n.id)).join('')||empty('暂无公告')}</section>
 <section class="card area recent">${head('最近成果','library','查看全部')}${recent(data.outputs)}</section></div>`
}
export function entry(register){
 if(restricted)register=false
 return `<div class="auth card"><div class="hero">${logo}<h2>创作，从这里开始。</h2><p>一个工作台，管理工具、任务和成果。</p><img src="${art}" alt=""></div>
 <form class="popup" data-op="${register?'register':'login'}"><h1>${register?'注册账号':'欢迎回来'}</h1>
 <label>账号<input name="username" placeholder="请输入账号" autocomplete="username" required></label>
 ${register?'<label>显示名称<input name="display" placeholder="选填" maxlength="60"></label>':''}
 <label>密码<input type="password" name="password" autocomplete="${register?'new-password':'current-password'}" placeholder="请输入密码" required></label>
 <div class="problem" role="alert"></div><button class="solid">${register?'注册并进入工作台':'登录'}</button>
 ${restricted?'':button(register?'signin':'signup',register?'已有账号，去登录':'还没有账号？注册','link')}<small>${restricted?'仅限指定普通账号登录 · 暂不开放注册':staff?'仅限办公网内本人账号使用':'仅限隔离验证 · 请勿使用真实业务资料'}</small></form></div>`
}
