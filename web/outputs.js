import {button,esc,empty,titlebar} from './portal.js'
import {playButton} from './preview.js'
import {icon} from './art.js'
import {batchNo,stamp} from './tasks.js'
const state=f=>f.saved?'已保存 · 不可重下':f.expired?'已过期':'查看下载资格'
export function recent(rows){
 return rows.length?`<div class="gallery">${rows.slice(0,5).map(f=>button('job',`<div class="photo">${icon('film')}<b>${String(f.ordinal).padStart(2,'0')}</b><span>${f.seconds.toFixed(1)} 秒</span></div>
 <span class="text">${esc(f.title||batchNo(f))} · ${f.ordinal}</span><small>${state(f)}</small>`,'shot',f.batch)).join('')}</div>`:empty('剪辑完成后将在这里展示')
}
export function library(data){
 return titlebar('我的成果','先预览，再到任务详情逐条下载 MP4。',button('work','开始剪辑','solid'))+
 '<div class="stack">'+(data.batches.filter(b=>b.published).map(b=>`<section class="area card"><div class="between"><h2>${esc(b.title)} · ${batchNo(b)}</h2>${button('job','查看详情','outline',b.batch)}</div>
 ${data.outputs.filter(f=>f.batch===b.batch).map(f=>`<div class="between row wrap"><span>成片 ${f.ordinal}　<small>${stamp(f.published)}　·　${f.seconds.toFixed(1)} 秒</small></span>
 <div class="flex">${playButton(f)}${button('effect','效果反馈','link',f.film)}${f.saved||f.expired?'<span class="badge grey">'+state(f)+'</span>':button('job',state(f),'outline mini',b.batch)}</div></div>`).join('')}</section>`).join('')||empty('暂无成片，'+button('new','新建空白剪辑','link')))+'</div>'
}
