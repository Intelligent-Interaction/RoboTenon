const $=s=>document.querySelector(s), el=id=>document.getElementById(id)
let state, token='local', eye=0, count=0, last=0, pending=false
const arms=['left_arm','right_arm'], fresh=[0,0,0]
let sequence=0
function log(text,bad=false){
 el('log').textContent=text;el('log').className='notice'+(bad?' warn':'')
 const row=document.createElement('p')
 row.textContent=new Date().toLocaleTimeString()+' '+text
 el('records').prepend(row)
 if(el('records').children.length>20)el('records').lastChild.remove()
}
let held=null, faultShown=''
const speed=el('speed')
const MIN_SPEED=.5, MAX_SPEED=100
// Log scale: one slider covers 0.5 mm/s fine steps up to 100 mm/s.
const speedValue=()=>MIN_SPEED*Math.pow(MAX_SPEED/MIN_SPEED,Number(speed.value)/1000)
const fmtSpeed=v=>v<10?v.toFixed(1):String(Math.round(v))
function dirRow(label,attr,key,leftText,rightText,sign=-1){
 const button=(text,step)=>'<button disabled data-'+attr+'="'+key+','+step+'" aria-label="'+label+text.replace(/[^\u4e00-\u9fa5A-Za-z]/g,'')+'">'+text+'</button>'
 return '<div class="axis"><div>'+label+'</div><div>'+button(leftText,sign)+button(rightText,-sign)+'</div></div>'
}
const jointRow=(label,group,joint,leftText,rightText,sign)=>dirRow(label,'joint',group+','+joint,leftText,rightText,sign)
const baseRow=(label,axis,leftText,rightText,sign)=>dirRow(label,'base',axis,leftText,rightText,sign)
const rotRow=(label,arm,axis,neg,pos)=>{const side=arm==='left_arm'?'左臂':'右臂'
 return '<div class="axis"><div>'+label+'</div><div>'+
 '<button disabled data-arm="'+arm+'" data-cmd="'+axis+',-1" aria-label="'+side+label+neg+'">'+neg+'</button>'+
 '<button disabled data-arm="'+arm+'" data-cmd="'+axis+',1" aria-label="'+side+label+pos+'">'+pos+'</button></div></div>'}
speed.oninput=()=>{el('rate').textContent=fmtSpeed(speedValue())+' mm/s'}
async function request(url,data){
 const res=await fetch(url,{...(data?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}:{}),signal:AbortSignal.timeout(2500)})
 const d=await res.json();if(!res.ok)throw Error(d.error||'连接异常');return d
}
;['头部相机','左腕相机','右腕相机'].forEach((name,i)=>{
 const f=document.createElement('figure')
 f.innerHTML='<img alt=""><figcaption>'+name+'</figcaption><span class="tag">连接中</span>'
 $('.views').append(f)
 const img=f.firstChild, badge=f.lastChild
 f.onclick=()=>document.fullscreenElement?document.exitFullscreen():f.requestFullscreen()
 async function loop(){
  const t=performance.now()
  try{
   if(!document.hidden){
    const res=await fetch('/cam/'+(i||eye),{signal:AbortSignal.timeout(1200)})
    if(!res.ok)throw Error()
    const url=URL.createObjectURL(await res.blob()),old=img.src
    img.src=url; if(old)URL.revokeObjectURL(old)
    await img.decode(); fresh[i]=performance.now();if(!i)count++
    img.style.opacity=1;badge.hidden=true
   }
  }catch{img.style.opacity=.18;badge.hidden=false;badge.className='tag';badge.textContent='信号中断'}
  setTimeout(loop,document.hidden?600:Math.max(10,105-(performance.now()-t)))
 }
 loop()
})
el('eye').onclick=()=>{eye=eye?0:3;el('eye').textContent='头部 · '+(eye?'右':'左')+'目 ⇄'}
setInterval(()=>{el('fps').textContent=count+' 帧/秒';count=0},1000)
const directions=[['↑ 前',0,1],['⇧ 上',2,1],['← 左',1,1],['→ 右',1,-1],['↓ 后',0,-1],['⇩ 下',2,-1]]
function armCard(arm,index){
 const name=index?'右臂':'左臂', side=index?'right':'left'
 const keys=directions.map(([text,axis,step])=>
  '<button disabled data-arm="'+arm+'" data-cmd="'+axis+','+step+'" aria-label="'+name+'向'+text.replace(/[↑⇧←→↓⇩ ]/g,'')+'">'+text+'</button>')
 return '<article class="'+(index?'armR':'armL')+'" aria-label="'+name+'末端控制"><div class="row"><h3>'+name+'</h3><small class="push">夹爪</small></div>'+
  '<div class="grip"><button data-grip="'+side+'" data-w="0" aria-label="'+name+'夹爪闭合">闭合</button>'+
   '<input type="range" min="0" max="100" step="1" id="'+arm+'grip" data-grip="'+side+'" aria-label="'+name+'夹爪宽度">'+
   '<button data-grip="'+side+'" data-w="100" aria-label="'+name+'夹爪张开">张开</button>'+
   '<output id="'+arm+'width">—</output></div>'+
  '<div class="coords">'+['X','Y','Z'].map((axis,i)=>'<span>'+axis+' <b id="'+arm+i+'">—</b></span>').join('')+'</div>'+
  '<div class="pad"><span></span>'+keys[0]+'<span></span>'+keys[1]+keys[2]+'<span>X/Y</span>'+keys[3]+'<span>Z</span><span></span>'+keys[4]+'<span></span>'+keys[5]+'</div>'+
  '<div class="extra">'+[['横滚','↺ 逆','↻ 顺'],['俯仰','↑ 仰','↓ 俯'],['偏航','← 转','→ 转']].map(([label,neg,pos],i)=>rotRow(label,arm,3+i,neg,pos)).join('')+
  jointRow('J7',arm,6,'↺ 反转','↻ 正转')+'</div></article>'
}
const miniCard=(title,rows)=>'<article class="mini"><h3>'+title+'</h3><div class="axes">'+rows+'</div></article>'
function draw(){
 el('leftPanel').innerHTML=armCard(arms[0],0)+
  miniCard('头部',jointRow('转向','head',0,'左转','右转',1)+jointRow('俯仰','head',1,'抬头','低头'))+
  miniCard('腰部',jointRow('转向','leg',3,'左转','右转',1)+jointRow('俯仰','leg',0,'后仰','前倾')+
   jointRow('侧倾','leg',4,'左倾','右倾',1)+jointRow('升降','leg',1,'下降','上升'))
 el('rightPanel').innerHTML=armCard(arms[1],1)+
  miniCard('底盘',baseRow('前后',0,'后退','前进')+baseRow('平移',1,'右移','左移',1)+baseRow('转向',2,'右转','左转',1))
 const row=(label,id,labels)=>'<div class="metric"><strong>'+label+'</strong>'+labels.map((l,i)=>'<span>'+l+'<output id="'+id+'-'+i+'">—</output></span>').join('')+'</div>'
 const joints=Array.from({length:7},(_,i)=>'J'+(i+1))
 el('metrics').innerHTML=row('左臂',arms[0],joints)+row('右臂',arms[1],joints)+row('躯干','leg',joints.slice(0,5))+row('头部','head',['转向','俯仰'])+row('底盘','odom',['X','Y','Z'])
 render()
}
function render(){
 if(!state)return
 mode()
 const s=state
 el('robotMode').textContent='仿真模式'
 el('robotMode').title=''
 for(const a of arms){
  for(let i=0;i<3;i++)el(a+i).textContent=s.poses[a]?(s.poses[a][i]*1000).toFixed(1):'—'
  el(a+'width').textContent=(s.widths[a]??'—')+(s.gripping?.[a]?' ⋯':'')
  const slider=el(a+'grip')
  if(slider&&slider!==document.activeElement&&Number.isFinite(s.widths[a]))slider.value=Math.round(s.widths[a])
 }
 for(const [k,len] of Object.entries({left_arm:7,right_arm:7,head:2,leg:5,odom:3})){
  const values=k==='odom'?s.odom?.position:s.q[k]
  for(let i=0;i<len;i++){
   const v=values?.[i]
   el(k+'-'+i).textContent=!Number.isFinite(v)?'—':k==='odom'?v.toFixed(3):(v*180/Math.PI).toFixed(1)+'°'
  }
 }
 el('base').textContent=s.battery.charging_status?'充电中':'底盘待机'
}
function mode(){
 const paused=!!state?.motion_disabled
 const busy=pending
 const available=!!last&&!!state
 document.querySelectorAll('[data-cmd],[data-joint],[data-base]').forEach(b=>{
  b.disabled=paused||!available||(held?held.button!==b:busy)
 })
 speed.disabled=paused||!!held||busy
 document.querySelectorAll('[data-grip]').forEach(b=>{b.disabled=paused||!available||!token||busy})
 el('mode').textContent=paused?'暂停':available?'运行中':'就绪'
 el('mode').className=available?'armed':'locked'
 document.body.classList.toggle('ready',available)
 el('speedTitle').textContent='速度'
 el('fault').hidden=!paused
 if(paused){
  el('fault').textContent=state.fault_text||'已暂停'
  if(faultShown!==state.fault_text){faultShown=state.fault_text;log('已暂停，当前只显示反馈数据。',true)}
 }
}
async function poll(){
 const t=performance.now()
 try{
 state=await request('/state');last=t
 el('online').textContent='● 已连接';el('online').className='ok'
 el('bat').textContent=Math.round(state.battery.battery_level)+'%'
 if(held&&(!connected()||state.motion_disabled))release()
 render()
 }catch{release();last=0;el('robotMode').textContent='仿真模式';el('online').textContent='连接中断';el('online').className='bad'}
 document.body.classList.toggle('offline',!last);mode();setTimeout(poll,350)
}
async function act(op){
 if(pending&&op!=='stop'&&op!=='lock')return
 const id=++sequence
 pending=true
 if(op==='lock'||op==='stop')release()
 mode()
 try{
  const d=await request('/action',{protocol:'hold-v1',op})
  if(id!==sequence)return
  if(d.token){
   token=d.token;state.armed=true
  }else if(state)state.armed=false
 }catch(e){if(id===sequence)log(e.message,true)}
 finally{pending=false;mode()}
}
// No unlock handshake: the server accepts commands directly, so the page is
// ready to move as soon as frames and state are flowing.
function connected(){
 return last&&[last,...fresh].every(t=>t>0&&performance.now()-t<850)
}
function showDistance(h,now){
 el('log').textContent='当前 · '+h.name+'　'+h.travel.toFixed(2)+' '+(h.unit||'mm')+'　'+((now-h.start)/1000).toFixed(2)+' s'
}
async function endRemote(h){
 try{
  const d=await request('/action',{op:'release',token:h.token,id:h.id})
  if(!held&&sequence===h.sequence)log(h.name+' · '+d.msg)
 }catch(e){if(!held&&sequence===h.sequence)log('请核对是否停止 · '+e.message,true)}
}
function release(e){
 const h=held
 if(!h||(e?.pointerId!=null&&e.pointerId!==h.pointer))return
 held=null
 clearTimeout(h.timer)
 h.button.classList.remove('pressed')
 if(h.button.hasPointerCapture(h.pointer))h.button.releasePointerCapture(h.pointer)
 if(h.id){log('已松开，等待停止反馈');endRemote(h)}
 else log('已松开，未持续按压')
 mode()
}
async function pulse(h){
 if(held!==h)return
 if(!connected()||document.hidden||!document.hasFocus())return release()
 {
  try{
   const d=await request('/action',{op:'pulse',id:h.id,seq:++h.seq,token:h.token,stamp:h.stamp})
   if(held!==h)return
   h.stamp=d.stamp;h.travel=d.mm;h.unit=d.unit||'mm'
   showDistance(h,performance.now())
  }catch(e){
   if(held===h){release();log(e.message,true)}
   return
  }
 }
 h.timer=setTimeout(()=>pulse(h),50)
}
async function grip(side,w){
 if(!token)return log('正在连接，请稍候',true)
 try{
  const d=await request('/action',{op:'gripper',token,side,width:Math.round(w)/1000})
  log(d.msg)
 }catch(e){log(e.message,true)}
}
el('panel').addEventListener('click',e=>{
 const b=e.target.closest('button[data-grip]')
 if(b&&!b.disabled)grip(b.dataset.grip,Number(b.dataset.w))
})
el('panel').addEventListener('change',e=>{
 const r=e.target.closest('input[data-grip]')
 if(r&&!r.disabled)grip(r.dataset.grip,Number(r.value))
})
el('panel').onpointerdown=async e=>{
 const b=e.target.closest('button[data-cmd],button[data-joint],button[data-base]')
 if(!b||b.disabled||!e.isPrimary||e.button!==0||held||pending||!state||state.moving)return
 e.preventDefault()
 if(state.motion_disabled)return
 if(!token)return log('正在连接，请稍候',true)
 if(!connected())return log('画面或状态过期，请检查连接',true)
 let group,kind,axis,step
 if(b.dataset.cmd){
  group=b.dataset.arm;kind='tool';[axis,step]=b.dataset.cmd.split(',').map(Number)
 }else if(b.dataset.joint){
  const p=b.dataset.joint.split(',');group=p[0];kind='joint';axis=Number(p[1]);step=Number(p[2])
 }else{
  group='base';kind='base';[axis,step]=b.dataset.base.split(',').map(Number)
 }
 b.setPointerCapture(e.pointerId)
 const h=held={button:b,pointer:e.pointerId,token,speed:speedValue(),name:b.getAttribute('aria-label'),
  start:performance.now(),travel:0,seq:0,sequence:++sequence}
 b.classList.add('pressed');mode()
 {
  try{
   const d=await request('/action',{op:'begin',token:h.token,group,kind,axis,step,speed:h.speed,stamp:state.stamp})
   h.id=d.id;h.stamp=d.stamp
   if(held!==h)return endRemote(h)
  }catch(err){if(held===h){release();log(err.message,true)}return}
 }
 pulse(h)
}
for(const event of ['pointerup','pointercancel','lostpointercapture'])window.addEventListener(event,release,true)
window.addEventListener('pointermove',e=>{
 if(!held||e.pointerId!==held.pointer)return
 const box=held.button.getBoundingClientRect()
 if(!(e.buttons&1)||e.clientX<box.left||e.clientX>box.right||e.clientY<box.top||e.clientY>box.bottom)release(e)
},true)
window.addEventListener('blur',()=>release())
window.addEventListener('pagehide',()=>release())
el('stop').onclick=()=>act('stop')
document.onkeydown=e=>{if(e.key==='Escape')act('stop')}
document.onvisibilitychange=()=>{if(document.hidden)release()}
draw();poll()
