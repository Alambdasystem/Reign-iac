'use strict';
const form=document.querySelector('#join'), statusLine=document.querySelector('#status');
let invite=location.hash.slice(1);
history.replaceState(null,'','/join');
if (/^[A-Za-z0-9_-]{43}$/.test(invite)) {
  form.hidden=false;
  statusLine.textContent='';
}
form.addEventListener('submit',async event=>{
  event.preventDefault();
  const button=form.querySelector('button');
  if(button.disabled || !invite)return;
  button.disabled=true;
  statusLine.textContent='Creating your account…';
  try {
    const response=await fetch('/join',{method:'POST',cache:'no-store',credentials:'same-origin',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({...Object.fromEntries(new FormData(form)),token:invite})});
    if(response.ok){
      invite=''; form.reset(); location.replace('/team'); return;
    }
    statusLine.textContent=({
      401:'This link is invalid, expired or already used. Try signing in or request a fresh link.',
      409:'That username is taken. Choose another one.',
      422:'Check your name and password, then try again.',
      429:'Please wait a minute before trying again.'
    })[response.status] || 'Registration is unavailable. Try again later.';
  }catch{
    statusLine.textContent='We couldn’t confirm registration. Try signing in before using the link again.';
  }
  button.disabled=false;
});
