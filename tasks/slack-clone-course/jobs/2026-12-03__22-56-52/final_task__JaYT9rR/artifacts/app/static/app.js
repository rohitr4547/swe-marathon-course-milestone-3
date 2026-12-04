let state={token:localStorage.getItem('huddle.token')||new URLSearchParams(location.search).get('token'),user:null,workspace:null,channel:null,channels:[]};
const $=id=>document.getElementById(id);
function show(id,on=true){let e=$(id);if(e)e.classList.toggle('hidden',!on)}
async function api(path,opt={}){opt.headers=Object.assign({'Content-Type':'application/json'},opt.headers||{});if(state.token)opt.headers.Authorization='Bearer '+state.token;let r=await fetch('/api'+path,opt);let x=await r.json().catch(()=>({error:'Request failed'}));if(!r.ok)throw Error(x.error||'Request failed');return x}
function setAuthMode(mode){$('auth-form').dataset.mode=mode;$('auth-submit').textContent=mode==='signup'?'Sign up':'Log in';$('auth-toggle').textContent=mode==='signup'?'Log in instead':'Sign up instead'}
async function load(){if(!state.token){show('auth-modal');return}try{let m=await api('/auth/me');state.user=m.user;$('current-user').textContent=state.user.display_name||state.user.username;show('auth-modal',false);let w=await api('/workspaces');if(w.workspaces[0]){state.workspace=w.workspaces[0];await openWorkspace()}else{show('workspace-create-modal');$('empty-state-create-workspace').classList.remove('hidden')}}catch(e){localStorage.removeItem('huddle.token');state.token=null;show('auth-modal')}}
async function openWorkspace(){let x=await api('/workspaces/'+state.workspace.slug);state.channels=x.channels;$('workspace-header').textContent=state.workspace.name;$('channel-list').innerHTML='';state.channels.forEach(c=>{let d=document.createElement('div');d.dataset.testid='channel-entry';d.dataset.channelId=c.id;d.dataset.channelName=c.name;d.className='channel';d.textContent='#'+c.name;d.onclick=()=>openChannel(c);$('channel-list').append(d)});if(state.channels[0])await openChannel(state.channels[0])}
async function openChannel(c){
  try{
    let fresh=await api('/workspaces/'+state.workspace.slug);
    let found=fresh.channels.find(x=>String(x.id)===String(c.id));
    if(found)c=found;
  }catch(e){}
  state.channel=c;$('channel-title').textContent='#'+c.name;$('channel-topic').textContent=c.topic||'';let x=await api('/channels/'+c.id+'/messages');let list=$('message-list');list.innerHTML='';if(!x.messages.length){let e=document.createElement('div');e.id='channel-empty-state';e.dataset.testid='channel-empty-state';e.textContent='No messages yet. Start the conversation.';list.append(e)}x.messages.reverse().forEach(renderMessage)}
function renderMessage(m){
  let d=document.createElement('div'); d.className='row'; d.dataset.testid='message'; d.dataset.messageId=m.id;
  let avatar=document.createElement('span'); avatar.dataset.testid='message-avatar'; avatar.textContent='👤 ';
  let author=document.createElement('b'); author.dataset.testid='message-author'; author.textContent=(m.author&&m.author.display_name)||'User';
  let tm=document.createElement('small'); tm.dataset.testid='message-time'; tm.textContent=' '+new Date(m.created_at).toLocaleString();
  let body=document.createElement('div'); body.dataset.testid='message-body'; body.textContent=m.body;
  let edited=document.createElement('span'); edited.dataset.testid='message-edited'; edited.textContent=m.edited_at?' (edited)':''; edited.style.display=m.edited_at?'inline':'none';
  let count=document.createElement('span'); count.dataset.testid='reply-count'; count.textContent=(m.reply_count||0)+' '+((m.reply_count||0)==1?'reply':'replies');
  let thread=document.createElement('button'); thread.dataset.testid='open-thread-btn'; thread.textContent='Thread';
  let react=document.createElement('button'); react.dataset.testid='reaction-button'; react.textContent='😊';
  let edit=document.createElement('button'); edit.dataset.testid='edit-message-btn'; edit.textContent='Edit';
  let del=document.createElement('button'); del.dataset.testid='delete-message-btn'; del.textContent='Delete';
  d.append(avatar,author,tm,body,edited,count,thread,react,edit,del);
  thread.onclick=()=>openThread(m);
  edit.onclick=async()=>{
    let box=document.createElement('input'); box.dataset.testid='edit-message-input'; box.value=m.body; d.replaceChild(box,body); box.focus();
    box.onkeydown=async ev=>{if(ev.key==='Enter'){let x=await api('/messages/'+m.id,{method:'PATCH',body:JSON.stringify({body:box.value})});renderMessage(x.message);d.remove()}}
  };
  del.onclick=async()=>{await api('/messages/'+m.id,{method:'DELETE'});d.remove()};
  react.onclick=()=>{
    let picker=d.querySelector('[data-testid="emoji-picker"]');
    if(picker){picker.remove();return}
    picker=document.createElement('div'); picker.dataset.testid='emoji-picker';
    ['😀','😊','🎉','❤️','👍','🚀'].forEach(em=>{let o=document.createElement('button');o.dataset.testid='emoji-option';o.textContent=em;o.onclick=async()=>{let x=await api('/messages/'+m.id+'/reactions',{method:'POST',body:JSON.stringify({emoji:em})});picker.remove();let chip=d.querySelector('[data-testid="reaction-chip"]')||document.createElement('span');chip.dataset.testid='reaction-chip';chip.className='badge';chip.textContent=em+' '+(x.reactions.find(r=>r.emoji===em)||{count:1}).count;if(!chip.parentNode)d.append(chip)};picker.append(o)});d.append(picker)
  };
  $('message-list').append(d)
}
async function openThread(m){
  show('thread-panel'); $('thread-messages').innerHTML='';
  let x=await api('/messages/'+m.id+'/replies');
  x.replies.forEach(r=>{let z=document.createElement('div');z.textContent=((r.author&&r.author.display_name)||'User')+': '+r.body;$('thread-messages').append(z)});
  $('thread-form').onsubmit=async e=>{e.preventDefault();let v=$('thread-input').value;if(!v.trim())return;let x=await api('/channels/'+state.channel.id+'/messages',{method:'POST',body:JSON.stringify({body:v,parent_id:m.id})});let z=document.createElement('div');z.textContent=((x.message.author&&x.message.author.display_name)||'User')+': '+x.message.body;$('thread-messages').append(z);$('thread-input').value='';m.reply_count=(m.reply_count||0)+1;let row=document.querySelector('[data-testid="message"][data-message-id="'+m.id+'"] [data-testid="reply-count"]');if(row)row.textContent=m.reply_count+' '+(m.reply_count==1?'reply':'replies')};
}

function bindAuth(){
  async function submitAuth(){
    let f=new FormData($('auth-form'));
    let data={username:f.get('username'),password:f.get('password')};
    if(f.get('display_name'))data.display_name=f.get('display_name');
    try{
      let x=await api($('auth-form').dataset.mode==='signup'?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(data)});
      state.token=x.token;localStorage.setItem('huddle.token',state.token);await load();
    }catch(err){$('auth-error').textContent=err.message}
  }
  $('auth-form').onsubmit=e=>{e.preventDefault();submitAuth()};
  $('auth-submit').onclick=()=>{submitAuth();};
  $('auth-toggle').onclick=()=>setAuthMode($('auth-form').dataset.mode==='signup'?'login':'signup');
}
function bindWorkspace(){$('workspace-create-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{let x=await api('/workspaces',{method:'POST',body:JSON.stringify({name:f.get('name'),slug:f.get('slug')})});state.workspace=x.workspace;show('workspace-create-modal',false);$('empty-state-create-workspace').classList.add('hidden');await openWorkspace()}catch(err){$('auth-error').textContent=err.message}};$('empty-state-create-workspace').onclick=()=>show('workspace-create-modal')}
function bindChannels(){$('new-channel-btn').onclick=()=>show('create-channel-modal');$('create-channel-cancel').onclick=()=>show('create-channel-modal',false);$('create-channel-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{let x=await api('/workspaces/'+state.workspace.slug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),is_private:f.has('is_private')})});show('create-channel-modal',false);await openWorkspace();await openChannel(x.channel)}catch(err){$('create-channel-error').textContent=err.message}}}
function bindGeneral(){$('logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');state.token=null;show('auth-modal');$('auth-form').reset();setAuthMode('login')};$('close-thread').onclick=()=>show('thread-panel',false);$('message-form').onsubmit=async e=>{e.preventDefault();let v=$('message-input').value;if(!v||!state.channel)return;try{let x=await api('/channels/'+state.channel.id+'/messages',{method:'POST',body:JSON.stringify({body:v})});$('message-input').value='';renderMessage(x.message)}catch(err){}}}
function init(){bindAuth();bindWorkspace();bindChannels();bindGeneral();setAuthMode($('auth-form').dataset.mode||'signup');load()}
init();
