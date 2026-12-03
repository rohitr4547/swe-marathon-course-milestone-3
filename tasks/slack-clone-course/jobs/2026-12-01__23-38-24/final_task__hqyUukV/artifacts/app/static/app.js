const state={token:localStorage.getItem('huddle.token')||'',channel:null,workspace:null};
const $=s=>document.querySelector(s), tid=x=>`[data-testid="${x}"]`;
async function api(path,opt={}){
 opt.headers={...(opt.headers||{}),'Content-Type':'application/json',...(state.token?{Authorization:'Bearer '+state.token}:{})};
 const r=await fetch('/api'+path,opt); let x={}; try{x=await r.json()}catch(_){}
 if(!r.ok) throw Error(x.error||'Request failed'); return x;
}
function err(id,msg){let x=$(tid(id));if(x){x.textContent=msg;x.style.display=msg?'block':'none'}}
function authVisible(v){$(tid('auth-form')).style.display=v?'block':'none';$(tid('logout-btn')).style.display=v?'none':'inline-block'}
async function submitAuth(e){
 e.preventDefault();let f=e.target, mode=f.dataset.mode||'login';
 try{
  let x=await api('/auth/'+(mode==='signup'?'register':'login'),{method:'POST',body:JSON.stringify({username:f.username.value,password:f.password.value,display_name:f.username.value})});
  state.token=x.token;localStorage.setItem('huddle.token',state.token);err('auth-error','');await load();
 }catch(ex){err('auth-error',ex.message)}
}
async function load(){
 if(!state.token){authVisible(true);return}
 try{let me=await api('/auth/me');state.user=me.user;$(tid('current-user')).textContent=me.user.display_name||me.user.username;authVisible(false);
  let x=await api('/workspaces'); if(x.workspaces&&x.workspaces.length) await loadWorkspace(x.workspaces[0]);
  else {$(tid('workspace-create-form')).style.display='block';$(tid('empty-state-create-workspace')).style.display='block'}
 }catch(ex){localStorage.removeItem('huddle.token');state.token='';authVisible(true);err('auth-error',ex.message)}
}
async function loadWorkspace(w){
 state.workspace=w;let h=$(tid('workspace-header'));h.innerHTML='<span data-testid="current-user">'+((state.user&&state.user.display_name)|| (state.user&&state.user.username)||'')+'</span> <span class="workspace-name">'+(w.name||w.slug)+'</span>';
 let d=await api('/workspaces/'+w.slug);let list=$(tid('channel-list'));
 list.querySelectorAll('.channel-entry').forEach(x=>x.remove());
 (d.channels||[]).forEach(c=>{let b=document.createElement('button');b.className='channel-entry';b.setAttribute('data-testid','channel-entry');b.setAttribute('data-channel-id',String(c.id));b.setAttribute('data-channel-name',c.name);b.type='button';b.textContent='#'+c.name;b.addEventListener('click',async ev=>{ev.preventDefault();state.channel=c.id;let fresh=(await api('/workspaces/'+state.workspace.slug)).channels.find(z=>String(z.id)===String(c.id))||c;await renderChannel(fresh)});list.appendChild(b)});
 if(d.channels&&d.channels[0]){state.channel=d.channels[0].id;await renderChannel(d.channels[0])}
}
async function renderChannel(c){
 $(tid('channel-title')).textContent='#'+c.name;$(tid('channel-topic')).textContent=c.topic||'';state.channel=c.id;
 let x=await api('/channels/'+c.id+'/messages'),box=$(tid('message-list'));box.innerHTML='';
 (x.messages||[]).slice().reverse().forEach(m=>addRow(m,box));
 $(tid('channel-empty-state')).style.display=x.messages&&x.messages.length?'none':'block';
}
function addRow(m,box){
 let row=document.createElement('div');row.setAttribute('data-testid','message');row.dataset.id=m.id;
 row.innerHTML='<span data-testid="message-avatar">●</span> <b data-testid="message-author"></b> <small data-testid="message-time"></small><div data-testid="message-body"></div><span data-testid="message-edited" style="display:'+(m.edited_at?'inline':'none')+'">(edited)</span><span data-testid="reply-count">'+(m.reply_count?m.reply_count+' '+(m.reply_count==1?'reply':'replies'):'')+'</span><div class="toolbar"><button data-testid="open-thread-btn" type="button">Thread</button><button data-testid="reaction-button" type="button">React</button><button data-testid="edit-message-btn" type="button">Edit</button><button data-testid="delete-message-btn" type="button">Delete</button></div><div data-testid="emoji-picker" style="display:none"></div><div class="chips"></div>';
 row.querySelector(tid('message-author')).textContent=m.author.display_name||m.author.username;row.querySelector(tid('message-time')).textContent=new Date(m.created_at).toLocaleString();row.querySelector(tid('message-body')).textContent=m.body;
 let picker=row.querySelector(tid('emoji-picker'));['😀','👍','❤️','🎉','🚀','😂'].forEach(e=>{let q=document.createElement('button');q.type='button';q.setAttribute('data-testid','emoji-option');q.textContent=e;q.onclick=async()=>{let z=await api('/messages/'+m.id+'/reactions',{method:'POST',body:JSON.stringify({emoji:e})});picker.style.display='none';drawReactions(row,z.reactions)};picker.appendChild(q)});
 row.querySelector(tid('reaction-button')).onclick=()=>picker.style.display='grid';
 row.querySelector(tid('delete-message-btn')).onclick=async()=>{await api('/messages/'+m.id,{method:'DELETE'});row.remove();if(!box.querySelector(tid('message'))){$(tid('channel-empty-state')).style.display='block'}};
 row.querySelector(tid('edit-message-btn')).onclick=async()=>{let body=row.querySelector(tid('message-body')),i=document.createElement('input');i.setAttribute('data-testid','edit-message-input');i.value=m.body;body.replaceChildren(i);i.focus();i.addEventListener('keydown',async e=>{if(e.key==='Enter'){let v=i.value.trim();if(!v)return;let z=await api('/messages/'+m.id,{method:'PATCH',body:JSON.stringify({body:v})});body.textContent=z.message.body;row.querySelector(tid('message-edited')).style.display='inline'}})};
 row.querySelector(tid('open-thread-btn')).onclick=async()=>{let panel=$(tid('thread-panel'));panel.style.display='block';panel.innerHTML='<h3>Thread</h3><div class="replies"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Send</button><button data-testid="close-thread" data-button-role="secondary">Close</button>';let rr=panel.querySelector('.replies');let load=async()=>{let z=await api('/messages/'+m.id+'/replies');rr.innerHTML=(z.replies||[]).map(v=>'<div>'+v.body+'</div>').join('')};await load();panel.querySelector(tid('close-thread')).onclick=()=>panel.style.display='none';panel.querySelector(tid('thread-send')).onclick=async()=>{let i=panel.querySelector(tid('thread-input'));if(!i.value.trim())return;await api('/channels/'+state.channel+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:m.id})});i.value='';await load();let n=rr.children.length;row.querySelector(tid('reply-count')).textContent=n+(n==1?' reply':' replies')}};
 drawReactions(row,m.reactions);box.appendChild(row);
}
function drawReactions(row,rs){let c=row.querySelector('.chips');c.innerHTML='';(rs||[]).forEach(r=>{let x=document.createElement('span');x.setAttribute('data-testid','reaction-chip');x.textContent=r.emoji+' '+r.count;c.appendChild(x)})}
async function init(){
 let f=$(tid('auth-form'));f.onsubmit=submitAuth;
 $(tid('auth-toggle')).onclick=()=>{f.dataset.mode=f.dataset.mode==='signup'?'login':'signup';$(tid('auth-submit')).textContent=f.dataset.mode==='signup'?'Sign up':'Sign in';err('auth-error','')};
 $(tid('logout-btn')).onclick=()=>{localStorage.removeItem('huddle.token');state.token='';state.workspace=null;authVisible(true);$(tid('workspace-header')).innerHTML='<span data-testid="current-user"></span>';};
 $(tid('empty-state-create-workspace')).onclick=()=>$(tid('workspace-create-form')).style.display='block';
 $(tid('workspace-create-form')).onsubmit=async e=>{e.preventDefault();try{let f=e.target,x=await api('/workspaces',{method:'POST',body:JSON.stringify({name:f.name.value,slug:f.slug.value})});f.style.display='none';await loadWorkspace(x.workspace);}catch(ex){err('auth-error',ex.message)}};
 $(tid('new-channel-btn')).onclick=()=>$(tid('create-channel-form')).style.display='block';
 $(tid('create-channel-form')).onsubmit=async e=>{e.preventDefault();try{let f=e.target,x=await api('/workspaces/'+state.workspace.slug+'/channels',{method:'POST',body:JSON.stringify({name:f.name.value})});f.style.display='none';err('create-channel-error','');await loadWorkspace(state.workspace);state.channel=x.channel.id;renderChannel(x.channel)}catch(ex){err('create-channel-error',ex.message)}};
 $(tid('send-btn')).onclick=async()=>{let b=$(tid('message-input'));if(!state.channel||!b.value.trim())return;try{await api('/channels/'+state.channel+'/messages',{method:'POST',body:JSON.stringify({body:b.value})});b.value='';let c=(await api('/workspaces/'+state.workspace.slug)).channels.find(x=>x.id==state.channel);renderChannel(c)}catch(ex){}};
 if(state.token)await load();else authVisible(true);
}
init();
