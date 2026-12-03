const SLUG=location.pathname.split("/")[2]||"star-kebab",API=`/api/r/${SLUG}`,$=s=>document.querySelector(s);
const eur=c=>(c/100).toFixed(2).replace(".",",")+" €";
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
async function api(p,o={},auth){const h={"Content-Type":"application/json"};if(auth)h.Authorization="Bearer "+(localStorage.getItem("tok-"+SLUG)||"");
 const r=await fetch(API+p,{method:o.method||"GET",headers:h,body:o.body?JSON.stringify(o.body):undefined});
 if(!r.ok){const e=new Error("HTTP "+r.status);e.status=r.status;throw e}return r.json()}
function loginUI(box,onok,title){box.hidden=false;box.innerHTML=`<div class="card" style="max-width:380px;margin:40px auto"><h2>${title}</h2><form id="lf" style="display:flex;flex-direction:column;gap:12px;margin-top:14px"><div><label>Usuario</label><input name="u" autocomplete="username" required></div><div><label>Contraseña</label><input name="p" type="password" autocomplete="current-password" required></div><p class="err" id="le"></p><button class="btn">Entrar</button></form></div>`;
 $("#lf").onsubmit=async e=>{e.preventDefault();const f=new FormData(e.target);try{const r=await api("/login",{method:"POST",body:{username:f.get("u"),password:f.get("p")}});localStorage.setItem("tok-"+SLUG,r.token);box.hidden=true;onok(r.role)}catch(x){$("#le").textContent="Usuario o contraseña incorrectos"}}}
function live(path,fn){let ws,n=0,dead=false;const open=()=>{ws=new WebSocket((location.protocol=="https:"?"wss://":"ws://")+location.host+path);ws.onmessage=()=>fn();ws.onopen=()=>n=0;ws.onclose=()=>{if(!dead)setTimeout(open,Math.min(10000,1000*++n))}};open();return()=>{dead=true;ws.close()}}
