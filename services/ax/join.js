'use strict';
const form=document.querySelector('#join'), statusLine=document.querySelector('#status');
const fragment=location.hash.slice(1);
const group=/^group=[0-9a-f-]{36}\.[A-Za-z0-9_-]{43}$/.test(fragment);
let invite=/^[A-Za-z0-9_-]{43}$/.test(fragment)?fragment:'';
if(group) sessionStorage.setItem('groupInvite',fragment.slice(6));
history.replaceState(null,'','/join');
if(invite){
  document.querySelector('h1').textContent='Join your team';
  document.querySelector('main > p').textContent='You are joining the shared workspace. All members can see shared rooms and their history.';
}else{
  document.querySelector('#loginLabel').textContent='Email';
  const email=form.elements.username;
  email.type='email';email.removeAttribute('pattern');email.maxLength=254;
  document.querySelector('#nameHint').textContent='Use this email to sign in again.';
  form.querySelector('button').textContent='Create account and start chatting';
  if(group){
    document.querySelector('h1').textContent='Join a group chat';
    document.querySelector('main > p').textContent='Sign in or create an account, then confirm you want to join. People in the chat will see your name and messages.';
    fetch('/api/me',{cache:'no-store'}).then(r=>{if(r.ok)location.replace('/team')}).catch(()=>{});
  }
}
if(fragment && !invite && !group){
  statusLine.textContent='Invalid invitation. Ask for a new link.';
}else{
  form.hidden=false;
  statusLine.textContent='';
}
form.addEventListener('submit',async event=>{
  event.preventDefault();
  const button=form.querySelector('button');
  if(button.disabled)return;
  button.disabled=true;
  statusLine.textContent='Creating your account…';
  try {
    const response=await fetch(invite?'/join':'/signup',{method:'POST',cache:'no-store',credentials:'same-origin',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({...Object.fromEntries(new FormData(form)),...(invite?{token:invite}:{})})});
    if(response.ok){
      invite=''; form.reset(); location.replace('/team'); return;
    }
    statusLine.textContent=({
      401:'This link is invalid, expired or already used. Try signing in or request a fresh link.',
      409:'This login is taken. Try signing in instead.',
      422:'Check your name and password, then try again.',
      429:'Please wait a minute before trying again.'
    })[response.status] || 'Registration is unavailable. Try again later.';
  }catch{
    statusLine.textContent='We couldn’t confirm registration. Try signing in before using the link again.';
  }
  button.disabled=false;
});
