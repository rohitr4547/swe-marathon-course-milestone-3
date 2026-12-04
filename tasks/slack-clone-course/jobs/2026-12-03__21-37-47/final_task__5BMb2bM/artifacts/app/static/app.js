let state={token:localStorage.getItem('huddle.token'),workspace:null,channel:null,register:false,currentMessage:null};
const $=s=>document.querySelector(s);
const esc=x=>String(x).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function api(path,opt={}){opt.headers={...(opt.headers||{}),'Content-Type':'application/json',...(state.token?{Authorization:'Bearer '+state.token}:{})};const r=await fetch('/api'+path,opt),x=await r.json().catch(()=>({}));if(!r.ok)throw Error(x.error||'Request failed');return x}
function hide(e,v){if(e)e.classList.toggle('hidden',v)}
function error(t){const e=$('[data-testid="auth-error"]');e.textContent=t;e.style.display='block'}
function renderChannels(cs){const e=$('[data-testid="channel-list"]');e.innerHTML='';cs.forEach(c=>{const b=document.createElement('button');b.dataset.testid='channel-entry';b.dataset.channelId=c.id;b.dataset.channelName=c.name;b.textContent='#'+c.name;b.onclick=()=>selectChannel(c);e.appendChild(b)})}
function toolbarButton(test,text){const b=document.createElement('button');b.dataset.testid=test;b.textContent=text;return b}
async function renderMessages(){
 if(!state.channel)return;
 const x=await api('/channels/'+state.channel.id+'/messages'),e=$('[data-testid="message-list"]');e.innerHTML='';
 const empty=$('[data-testid="channel-empty-state"]');
 if(!x.messages.length){empty.textContent='No messages yet.';empty.style.display='block';return}
 empty.style.display='none';
 x.messages.slice().reverse().forEach(m=>{
  const row=document.createElement('div');row.className='msg';row.dataset.testid='message';row.dataset.messageId=m.id;
  row.innerHTML='<span data-testid="message-avatar" style="display:inline-block;width:28px;height:28px;border-radius:50%;background:#36c;color:#fff;text-align:center;padding-top:5px;box-sizing:border-box">'+esc((m.author.username||'?')[0].toUpperCase())+'</span> <b data-testid="message-author">'+esc(m.author.username)+'</b> <span data-testid="message-time">'+new Date(m.created_at).toLocaleString()+'</span> <span data-testid="message-body">'+esc(m.body)+'</span>';
  if(m.edited_at){const z=document.createElement('span');z.dataset.testid='message-edited';z.textContent=' (edited)';row.appendChild(z)}
  const rc=document.createElement('span');rc.dataset.testid='reply-count';rc.textContent=m.reply_count?' '+m.reply_count+' '+(m.reply_count===1?'reply':'replies'):'';row.appendChild(rc);
  const reactions=document.createElement('span');(m.reactions||[]).forEach(r=>{const z=document.createElement('span');z.dataset.testid='reaction-chip';z.textContent=r.emoji+' '+r.count;reactions.appendChild(z)});row.appendChild(reactions);
  const bar=document.createElement('div');bar.className='toolbar';
  const edit=toolbarButton('edit-message-btn','Edit'),del=toolbarButton('delete-message-btn','Delete'),thread=toolbarButton('open-thread-btn','Thread'),react=toolbarButton('reaction-button','😀');bar.append(edit,del,thread,react);row.appendChild(bar);
  edit.onclick=()=>{const inp=document.createElement('input');inp.dataset.testid='edit-message-input';inp.value=m.body;row.querySelector('[data-testid="message-body"]').replaceWith(inp);inp.focus();inp.onkeydown=async ev=>{if(ev.key==='Enter'){await api('/messages/'+m.id,{method:'PATCH',body:JSON.stringify({body:inp.value})});await renderMessages()}}};
  del.onclick=async()=>{await api('/messages/'+m.id,{method:'DELETE'});await renderMessages()};
  thread.onclick=()=>openThread(m);
  react.onclick=()=>openPicker(row,m);
  e.appendChild(row);
 })
}
async function openThread(m){state.currentMessage=m;const panel=$('[data-testid="thread-panel"]');hide(panel,false);const x=await api('/messages/'+m.id+'/replies');let list=panel.querySelector('.thread-items');if(!list){list=document.createElement('div');list.className='thread-items';panel.insertBefore(list,panel.querySelector('[data-testid="thread-input"]'))}list.innerHTML=(x.replies||[]).map(r=>'<div>'+esc(r.body)+'</div>').join('')}
function openPicker(row,m){let p=row.querySelector('[data-testid="emoji-picker"]');if(p){p.remove();return}p=document.createElement('div');p.dataset.testid='emoji-picker';['😀','👍','❤️','🎉','😂','👀','🔥','✅'].forEach(em=>{const b=document.createElement('button');b.dataset.testid='emoji-option';b.textContent=em;b.onclick=async()=>{await api('/messages/'+m.id+'/reactions',{method:'POST',body:JSON.stringify({emoji:em})});p.remove();await renderMessages()};p.appendChild(b)});row.appendChild(p)}
async function selectChannel(c){if(state.workspace){try{const d=await api('/workspaces/'+state.workspace.slug);const fresh=d.channels.find(x=>String(x.id)===String(c.id));if(fresh)c=fresh}catch(e){}}state.channel=c;$('[data-testid="channel-title"]').textContent='# '+c.name;$('[data-testid="channel-topic"]').textContent=c.topic||'';await renderMessages()}
async function load(){if(!state.token){hide($('#auth-modal'),false);return}try{const me=await api('/auth/me');$('[data-testid="current-user"]').textContent=me.user.display_name||me.user.username;hide($('#auth-modal'),true);const x=await api('/workspaces');if(x.workspaces[0]){state.workspace=x.workspaces[0];$('[data-testid="workspace-header"]').textContent=state.workspace.name;const d=await api('/workspaces/'+state.workspace.slug);renderChannels(d.channels);if(d.channels[0])await selectChannel(d.channels[0])}}catch(e){localStorage.removeItem('huddle.token');state.token=null;hide($('#auth-modal'),false)}}
async function init(){
$('[data-testid="auth-toggle"]').onclick=()=>{state.register=!state.register;$('[data-testid="auth-submit"]').textContent=state.register?'Sign up':'Log in';$('[data-testid="auth-form"]').dataset.mode=state.register?'register':'login'};
$('[data-testid="auth-form"]').onsubmit=async e=>{e.preventDefault();const f=new FormData(e.target);try{const x=await api(state.register?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify({username:f.get('username'),password:f.get('password'),display_name:f.get('display_name')||f.get('username')})});state.token=x.token;localStorage.setItem('huddle.token',x.token);await load()}catch(x){error(x.message)}};
$('[data-testid="logout-btn"]').onclick=()=>{localStorage.removeItem('huddle.token');state.token=null;state.workspace=null;state.channel=null;state.register=false;$('[data-testid="auth-submit"]').textContent='Log in';$('[data-testid="auth-form"]').dataset.mode='login';hide($('#auth-modal'),false)};
$('[data-testid="empty-state-create-workspace"]').onclick=()=>hide($('[data-testid="workspace-create-form"]'),false);
$('[data-testid="workspace-create-form"]').onsubmit=async e=>{e.preventDefault();const f=new FormData(e.target);try{const x=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:f.get('slug'),name:f.get('name')})});state.workspace=x.workspace;$('[data-testid="workspace-header"]').textContent=x.workspace.name;renderChannels([x.general_channel]);await selectChannel(x.general_channel);hide(e.target,true)}catch(x){error(x.message)}};
$('[data-testid="new-channel-btn"]').onclick=()=>hide($('#create-channel-modal'),false);
$('[data-testid="create-channel-form"]').onsubmit=async e=>{e.preventDefault();const f=new FormData(e.target);try{const x=await api('/workspaces/'+state.workspace.slug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),is_private:$('[data-testid="create-channel-private"]').checked})});const d=await api('/workspaces/'+state.workspace.slug);renderChannels(d.channels);await selectChannel(x.channel);hide($('#create-channel-modal'),true)}catch(x){const q=$('[data-testid="create-channel-error"]');q.textContent=x.message;q.style.display='block'}};
$('[data-testid="create-channel-cancel"]').onclick=()=>hide($('#create-channel-modal'),true);
$('[data-testid="send-btn"]').onclick=async()=>{const i=$('[data-testid="message-input"]');if(i.value.trim()&&state.channel){await api('/channels/'+state.channel.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';await renderMessages()}};
$('[data-testid="thread-send"]').onclick=async()=>{if(state.currentMessage){const i=$('[data-testid="thread-input"]');if(i.value.trim()){await api('/channels/'+state.channel.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:state.currentMessage.id})});i.value='';await openThread(state.currentMessage);await renderMessages()}}};
$('[data-testid="close-thread"]').onclick=()=>hide($('[data-testid="thread-panel"]'),true);
await load()
}
init();
