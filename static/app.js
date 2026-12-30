const root=document.documentElement;
const btn=document.createElement('button');btn.className='theme';btn.type='button';
const paint=()=>btn.textContent=root.dataset.theme==='dark'?'Light mode':'Dark mode';
try{root.dataset.theme=localStorage.getItem('theme')||'light'}catch(e){}
btn.onclick=()=>{root.dataset.theme=root.dataset.theme==='dark'?'light':'dark';try{localStorage.setItem('theme',root.dataset.theme)}catch(e){}paint()};
paint();document.querySelector('.topbar nav').append(btn);
document.querySelectorAll('.flash').forEach(f=>{const x=document.createElement('button');x.textContent='✕';x.ariaLabel='Dismiss';x.onclick=()=>f.remove();f.append(x)});
const box=document.querySelector('#ticket-queue, .ticket-list');
if(box){
 const rows=[...box.querySelectorAll('tbody tr, .stub')];
 const bar=document.createElement('div');bar.className='filters';
 bar.innerHTML='<input placeholder="Search tickets" aria-label="Search tickets"><select aria-label="Status"><option value="">All statuses</option><option>READY</option><option>ASSIGNED</option><option>IN PROGRESS</option><option>WAITING</option><option>RESOLVED</option><option>CLOSED</option></select>';
 (box.querySelector('.results-table-wrap')||box.querySelector('.stub'))?.before(bar);
 const [q,s]=bar.children;
 bar.oninput=()=>rows.forEach(r=>r.hidden=!(r.textContent.toLowerCase().includes(q.value.toLowerCase())&&(!s.value||r.querySelector('.status-pill').textContent.trim()===s.value)));
}
document.querySelectorAll('textarea[maxlength]').forEach(t=>{const c=document.createElement('small');t.after(c);(t.oninput=()=>c.textContent=t.value.length+' / '+t.maxLength)()});

// Add the security token to every form that does not already have it
const token=document.querySelector('meta[name="csrf-token"]')?.content;
document.querySelectorAll('form[method="post" i]').forEach(f=>{
 if(token&&!f.querySelector('[name="_csrf_token"]'))f.insertAdjacentHTML('beforeend',`<input type="hidden" name="_csrf_token" value="${token}">`);
});

// Drag a card to another column to change its status
let dragged;
document.querySelectorAll('.card').forEach(c=>c.ondragstart=e=>{dragged=c;e.dataTransfer.setData('text',c.dataset.id)});
document.querySelectorAll('.lane').forEach(l=>{
 l.ondragover=e=>{e.preventDefault();l.classList.add('over')};
 l.ondragleave=()=>l.classList.remove('over');
 l.ondrop=e=>{e.preventDefault();l.classList.remove('over');
  const b=dragged?.querySelector(`button[value="${l.dataset.status}"]`);
  if(b)b.click();else if(dragged&&!l.contains(dragged))alert("That ticket can't move to this column.")};
});

// Board search and late-only filter
const find=document.querySelector('#find'),lateOnly=document.querySelector('#lateonly');
const filterBoard=()=>document.querySelectorAll('.card').forEach(c=>c.hidden=!c.textContent.toLowerCase().includes(find.value.toLowerCase())||(lateOnly.checked&&!c.querySelector('.late')));
if(find)find.oninput=lateOnly.onchange=filterBoard;

// Quick fixes suggested while a ticket is being typed
const HELP={'wi-?fi|internet|network':'Forget the network, reconnect, then restart the device.','password|locked|login':'Check Caps Lock. A locked account may unlock after a short wait.','printer|print':'Check paper and power, then clear the print queue.','mouse|keyboard':'Unplug it and try another USB port.','vpn':'Check your internet works without the VPN, then reconnect.','slow|hang|freez':'Restart and close apps you are not using.'};
const desc=document.querySelector('textarea[name="description"]'),title=document.querySelector('input[name="title"]');
if(desc){
 const tips=document.createElement('div');tips.className='tips';tips.hidden=true;desc.closest('label').after(tips);
 const suggest=()=>{const text=(title?.value+' '+desc.value).toLowerCase();const hit=Object.keys(HELP).filter(k=>new RegExp(k).test(text)).slice(0,2);
  tips.hidden=!hit.length;tips.textContent=hit.length?'Try this first: '+hit.map(k=>HELP[k]).join(' '):''};
 desc.addEventListener('input',suggest);title?.addEventListener('input',suggest);
}
