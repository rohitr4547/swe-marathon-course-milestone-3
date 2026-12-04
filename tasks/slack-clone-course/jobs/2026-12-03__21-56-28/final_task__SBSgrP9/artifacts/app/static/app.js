const state={token:new URLSearchParams(location.search).get('token')||localStorage.getItem('huddle.token'),user:null,workspace:null,channel:null};
const $=s=>document.querySelector(s), tid=x=>`[data-testid="${x}"]`;
async function api(path,opt={}){opt.headers={...(opt.headers||{}),...(state.token?{Authorization:'Bearer '+state.token}:{})};if(opt.body&&typeof opt.body!=='string'){opt.headers['Content-Type']='application/json';opt.body=JSON.stringify(opt.body)}let r=await fetch('/api'+path,opt);return {status:r.status,data:await r.json().catch(()=>({}))}}
function showAuth(v){$('#auth-modal').hidden=!v}
function setError(id,text){let x=$(tid(id));if(x){x.textContent=text;x.style.display=text?'block':'none'}}
async function auth(e){e.preventDefault();let f=new FormData(e.target), signup=e.target.dataset.mode==='signup';let body={username:f.get('username'),password:f.get('password')};if(signup)body.display_name=f.get('display_name')||undefined;let r=await api(signup?'/auth/register':'/auth/login',{method:'POST',body});if(r.status>=300){setError('auth-error',r.data.error||'Invalid input');return}state.token=r.data.token;localStorage.setItem('huddle.token',state.token);showAuth(false);await load()}
async function load(){let m=await api('/auth/me');if(m.status!==200){state.token=null;localStorage.removeItem('huddle.token');showAuth(true);return}state.user=m.data.user;$(tid('current-user')).textContent=state.user.display_name||state.user.username;let w=await api('/workspaces');if(w.data.workspaces&&w.data.workspaces.length){state.workspace=w.data.workspaces[0];await refreshWorkspace()}else{$('#empty-state-create-workspace').style.display='block'}}
async function refreshWorkspace(){let r=await api('/workspaces/'+state.workspace.slug);$('#workspace-header').textContent=state.workspace.name;renderChannels(r.data.channels||[])}
function renderChannels(cs){let box=$(tid('channel-list'));box.innerHTML='';for(let c of cs){let b=document.createElement('button');b.type='button';b.dataset.testid='channel-entry';b.dataset.channelId=c.id;b.dataset.channelName=c.name;b.textContent='#'+c.name;b.className='row';b.onclick=()=>selectChannel(c);box.appendChild(b)}if(!state.channel&&cs[0])selectChannel(cs[0])}
async function selectChannel(c){if(state.workspace){let fresh=await api('/workspaces/'+state.workspace.slug);let found=(fresh.data.channels||[]).find(x=>String(x.id)===String(c.id));if(found)c=found}state.channel=c;$(tid('channel-title')).textContent='#'+c.name;$(tid('channel-topic')).textContent=c.topic||'';let r=await api('/channels/'+c.id+'/messages');renderMessages((r.data.messages||[]).reverse())}
function renderMessages(ms){
 let box=$(tid('message-list'));box.innerHTML='';
 $(tid('channel-empty-state')).style.display=ms.length?'none':'block';
 for(let m of ms){
  let d=document.createElement('div');d.dataset.testid='message';d.dataset.messageId=m.id;d.className='row';
  d.innerHTML=`<span data-testid="message-avatar">●</span> <b data-testid="message-author"></b> <span data-testid="message-time" class="muted"></span><span data-testid="message-edited" class="muted" style="margin-left:6px;${m.edited_at?'':'display:none'}">(edited)</span><div data-testid="message-body"></div><span data-testid="reply-count">${m.reply_count||0} ${(m.reply_count||0)==1?'reply':'replies'}</span><div class="toolbar"><button type="button" data-testid="open-thread-btn">Thread</button><button type="button" data-testid="edit-message-btn">Edit</button><button type="button" data-testid="delete-message-btn">Delete</button><button type="button" data-testid="reaction-button">😊</button></div><div data-testid="reaction-list"></div><div data-testid="edit-box" hidden><input data-testid="edit-message-input"></div>`;
  d.querySelector(tid('message-author')).textContent=m.author.display_name||m.author.username;
  d.querySelector(tid('message-time')).textContent=new Date(m.created_at).toLocaleString();
  d.querySelector(tid('message-body')).textContent=m.body;
  d.querySelector(tid('reply-count')).textContent=(m.reply_count||0)+' '+((m.reply_count||0)==1?'reply':'replies');
  drawReactions(d,m.reactions||[]);
  d.querySelector(tid('edit-message-btn')).onclick=()=>{let box=d.querySelector(tid('edit-box')),inp=d.querySelector(tid('edit-message-input'));box.hidden=false;inp.value=m.body;inp.focus();inp.onkeydown=async e=>{if(e.key==='Enter'){let r=await api('/messages/'+m.id,{method:'PATCH',body:{body:inp.value}});if(r.status<300)selectChannel(state.channel)}}};
  d.querySelector(tid('delete-message-btn')).onclick=async()=>{let r=await api('/messages/'+m.id,{method:'DELETE'});if(r.status<300)selectChannel(state.channel)};
  d.querySelector(tid('open-thread-btn')).onclick=()=>openThread(m,d);
  d.querySelector(tid('reaction-button')).onclick=()=>showPicker(d,m);
  box.appendChild(d);
 }
}
function drawReactions(row,rs){let box=row.querySelector(tid('reaction-list'));box.innerHTML='';for(let x of rs){let b=document.createElement('span');b.dataset.testid='reaction-chip';b.className='reaction-chip';b.textContent=x.emoji+' '+x.count;box.appendChild(b)}}
async function openThread(m,row){
 let panel=$(tid('thread-panel'));panel.hidden=false;panel.style.display='block';window.threadMessage=m;
 let r=await api('/messages/'+m.id+'/replies');let area=$('#thread-messages');area.innerHTML='';
 for(let x of (r.data.replies||[])){let d=document.createElement('div');d.textContent=(x.author.display_name||x.author.username)+': '+x.body;area.appendChild(d)}
 $(tid('thread-send')).onclick=async()=>{let inp=$(tid('thread-input'));if(!inp.value.trim())return;let z=await api('/channels/'+m.channel_id+'/messages',{method:'POST',body:{body:inp.value,parent_id:m.id}});if(z.status<300){let d=document.createElement('div');d.textContent=state.user.display_name+': '+inp.value;area.appendChild(d);inp.value='';row.querySelector(tid('reply-count')).textContent='1 reply'}};
 $(tid('close-thread')).onclick=()=>{panel.hidden=true;panel.style.display='none'};
}
function showPicker(row,m){
 let old=row.querySelector(tid('emoji-picker'));if(old)old.remove();
 let p=document.createElement('div');p.dataset.testid='emoji-picker';p.style.display='grid';p.style.gridTemplateColumns='repeat(6,1fr)';
 for(let e of ['😀','😂','😍','👍','🎉','❤️','🚀','😎']){let b=document.createElement('button');b.type='button';b.dataset.testid='emoji-option';b.textContent=e;b.onclick=async()=>{let r=await api('/messages/'+m.id+'/reactions',{method:'POST',body:{emoji:e}});if(r.status<300){drawReactions(row,r.data.reactions||[]);p.remove()}};p.appendChild(b)}
 row.appendChild(p);
}
async function createWorkspace(e){e.preventDefault();let f=new FormData(e.target),r=await api('/workspaces',{method:'POST',body:{name:f.get('name'),slug:f.get('slug')}});if(r.status>=300){setError('create-workspace-error',r.data.error||'Invalid workspace');return}state.workspace=r.data.workspace;await refreshWorkspace();e.target.hidden=true}
async function createChannel(e){e.preventDefault();if(!state.workspace)return;let f=new FormData(e.target),name=f.get('name'),r=await api('/workspaces/'+state.workspace.slug+'/channels',{method:'POST',body:{name,is_private:$('#create-channel-private').checked}});if(r.status>=300){setError('create-channel-error',r.data.error||'Invalid channel');return}setError('create-channel-error','');$('#create-channel-modal').hidden=true;await refreshWorkspace();let c=(await api('/workspaces/'+state.workspace.slug)).data.channels.find(x=>x.name===name);if(c)selectChannel(c)}
function init(){let af=$(tid('auth-form'));af.dataset.mode='signup';af.onsubmit=auth;$(tid('auth-toggle')).onclick=()=>{af.dataset.mode=af.dataset.mode==='signup'?'login':'signup';$(tid('auth-submit')).textContent=af.dataset.mode==='signup'?'Sign up':'Login'};$(tid('logout-btn')).onclick=()=>{state.token=null;localStorage.removeItem('huddle.token');state.workspace=null;showAuth(true)};$(tid('empty-state-create-workspace')).onclick=()=>{$(tid('workspace-create-form')).hidden=false};$(tid('workspace-create-form')).onsubmit=createWorkspace;$(tid('new-channel-btn')).onclick=()=>$('#create-channel-modal').hidden=false;$(tid('create-channel-form')).onsubmit=createChannel;$(tid('create-channel-cancel')).onclick=()=>$('#create-channel-modal').hidden=true;$(tid('send-btn')).onclick=async()=>{let i=$(tid('message-input'));if(!i.value.trim()||!state.channel)return;let r=await api('/channels/'+state.channel.id+'/messages',{method:'POST',body:{body:i.value}});if(r.status<300){i.value='';selectChannel(state.channel)}};showAuth(!state.token);if(state.token)load()}
init();
