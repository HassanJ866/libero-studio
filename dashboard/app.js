"use strict";
const el=id=>document.getElementById(id);
let episode=null, intervals=[], active=-1, revision=0, videos=[], playing=false, animation=0;
let apiRequestNumber=0;

const colors=["#3bc8d0","#ff823f","#d860cf","#eae95a","#95a7ff","#b3e98a","#edaec9","#d7d7df"];
async function api(view,params){
  const key="api-"+(++apiRequestNumber);
  setLoading(key,({library:"Reading recordings from Mosaico…",moments:"Querying recorded moments…",episode:"Reading the task recording…",motion:"Reading recorded scene motion…"})[view]||"Fetching recording data…");
  try{
    const response=await fetch("/api/"+view+"?"+new URLSearchParams(params));
    const value=await response.json();
    if(!response.ok)throw Error(value.error||response.statusText);
    return value;
  }finally{setLoading(key,null);}
}
const signals = [
  {key:"position",title:"End-effector position",unit:"m",names:["X","Y","Z"],read:p=>p.ee_pos},
  {key:"speed",title:"End-effector speed",unit:"mm/s",names:["Speed"],read:(p,i)=>{
    const prev=episode.rows[i-1];
    if(!prev?.[1].ee_pos || !p.ee_pos)return [];
    const dt=seconds(i)-seconds(i-1);
    return dt>0?[1000*Math.hypot(...p.ee_pos.map((v,j)=>v-prev[1].ee_pos[j]))/dt]:[];
  }},
  {key:"joints",title:"Arm joint positions",unit:"rad",prefix:"J",read:p=>p.joint_states},
  {key:"gripper",title:"Gripper finger positions",unit:"mm",prefix:"Finger ",read:p=>p.gripper_states?.map(v=>1000*v)},
  {key:"action",title:"Recorded action",unit:"command",prefix:"A",read:p=>p.action},
  {key:"reward",title:"Recorded reward",unit:"reward",names:["Reward"],read:p=>p.reward==null?[]:[p.reward],step:true},
  {key:"done",title:"Episode termination",unit:"0 / 1",names:["Done"],read:p=>p.done==null?[]:[Number(p.done)],step:true},
  {key:"state",title:"Observation state",unit:"recorded units",prefix:"S",read:p=>p.observation?.state}
];
let series=[], currentSignal, channelCount=0, plotBounds, cursorLine;
function prepareSignals(){
  series=signals.map(def=>({...def,rows:episode.rows.map(([,p],i)=>def.read(p,i)||[])}))
    .filter(def=>def.rows.some(row=>row.length));
  el("signal").replaceChildren(...series.map(s=>new Option(s.title+" ("+s.unit+")",s.key)));
  selectSignal();
}
function selectSignal(){
  currentSignal=series.find(s=>s.key===el("signal").value);
  if(!currentSignal){
    el("signalPlot").replaceChildren();
    el("signal").replaceChildren(new Option("No telemetry available",""));
    cursorLine=null;
    return;
  }
  channelCount=Math.max(...currentSignal.rows.map(row=>row.length));
  renderPlot();
}
function svgNode(tag,attrs){
  const node=document.createElementNS("http://www.w3.org/2000/svg",tag);
  for(const [k,v] of Object.entries(attrs))node.setAttribute(k,v);
  return node;
}
function renderPlot(){
  if(!currentSignal)return;
  const plot=el("signalPlot");plot.replaceChildren();
  const win=intervals[active];
  const first=win?.start??0,last=win?.end??episode.rows.length-1;
  const t0=seconds(first),t1=seconds(last);
  const x=i=>58+548*(seconds(i)-t0)/(t1-t0||1);
  let lo=Infinity,hi=-Infinity;
  for(let i=first;i<=last;i++)currentSignal.rows[i].forEach((v,j)=>{if(Number.isFinite(v)){lo=Math.min(lo,v);hi=Math.max(hi,v);}});
  if(!Number.isFinite(lo)){lo=0;hi=1;}
  if(lo===hi){lo-=0.5;hi+=0.5;}
  const y=v=>164-146*(v-lo)/(hi-lo);
  function label(x,y,text,anchor){const n=svgNode("text",{x,y,"text-anchor":anchor});n.textContent=text;plot.append(n);}
  if(active>=0){const {start,end}=intervals[active];plot.append(svgNode("rect",{x:x(start),y:18,width:x(end)-x(start),height:146,fill:"#183434"}));}
  for(let j=0;j<=4;j++){
    const v=lo+(hi-lo)*j/4;
    plot.append(svgNode("line",{x1:58,x2:606,y1:y(v),y2:y(v),stroke:"#34373a"}));
    label(51,y(v)+4,Number(v.toPrecision(4)).toString(),"end");
    label(58+548*j/4,188,(t0+(t1-t0)*j/4).toFixed(2)+" s",j===4?"end":j===0?"start":"middle");
  }
  for(let j=0;j<channelCount;j++){
    let path="",connected=false;
    for(let i=first;i<=last;i++){
      const v=currentSignal.rows[i][j];if(!Number.isFinite(v)){connected=false;continue;}
      path+=connected&&currentSignal.step?"H"+x(i)+"V"+y(v):(connected?"L":"M")+x(i)+","+y(v);
      connected=true;
    }
    plot.append(svgNode("path",{d:path,stroke:colors[j%colors.length],fill:"none","stroke-width":2,"vector-effect":"non-scaling-stroke"}));
  }
  cursorLine=svgNode("line",{y1:12,y2:168,stroke:"#fff","stroke-dasharray":"3 3"});plot.append(cursorLine);
  plotBounds={x,t0,t1,first,last};
  showSignal(Math.min(last,Math.max(first,Number(el("seek").value))));
}
function showSignal(i){
  if(!currentSignal||!cursorLine)return;
  const x=plotBounds.x(i);
  cursorLine.setAttribute("x1",x);cursorLine.setAttribute("x2",x);

}
el("signal").onchange=selectSignal;
el("signalPlot").onclick=e=>{
  if(!currentSignal)return;
  const svg=el("signalPlot"),point=new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse());
  const {t0,t1,first,last}=plotBounds,target=t0+(point.x-58)/548*(t1-t0);
  let i=first;while(i<last&&Math.abs(seconds(i+1)-target)<Math.abs(seconds(i)-target))i++;
  if(i<Number(el("seek").min)||i>Number(el("seek").max))chooseInterval(-1);
  pause();el("seek").value=i;sample();
};
function sample(seekVideo=true){
  const range=el("seek"),i=Number(range.value),[timestamp,payload]=episode.rows[i];

  el("time").textContent=(Number(timestamp)/1e9).toFixed(3)+" s";
  el("frameLabel").textContent="Sample "+(i+1)+" / "+episode.rows.length;
  el("prev").disabled=i===Number(range.min);el("next").disabled=i===Number(range.max);
  showSignal(i);
  if(seekVideo)syncScene();
  if(seekVideo===true)for(const video of videos)if(video.readyState && Math.abs(video.currentTime-seconds(i))>0.0001)video.currentTime=seconds(i);
}
let scene=null, sceneReady=false, scenePlayingOnLoad=false, clockOrigin=0;
let loadedXml=null, installedClip=null;
const switchCache=new Map();
// model-viewer 4.0 exposes playback, but no public clip replacement method.
// Keep its Three.js mixer access here; fall back to a complete GLB if unavailable.
function replayEngine(model){
  return model[Object.getOwnPropertySymbols(model).find(s=>s.description==="scene")];
}
function installMotion(tracks){
  const engine=replayEngine(scene);
  const original=engine?.animations?.[0];
  if(!original)return false;
  const clip=original.clone();
  const templates=new Map(original.tracks.map(t=>[t.name.split(".").pop(),t]));
  const times=Float32Array.from(episode.rows,(_,i)=>seconds(i));
  for(const [name,prop] of tracks)if(!templates.has(prop)||!engine.model.getObjectByName(name))return false;
  clip.tracks=tracks.map(([name,prop,encoded])=>{
    const track=templates.get(prop).clone(),bytes=Uint8Array.from(atob(encoded),c=>c.charCodeAt(0));
    track.name=name+"."+prop;track.values=new Float32Array(bytes.buffer);
    track.times=track.values.length===(prop==="position"?3:4)?new Float32Array([0]):times;
    return track;
  });
  clip.duration=times[times.length-1]+(times.length>1?times[1]:0.05);
  engine.mixer.stopAllAction();
  if(installedClip)engine.mixer.uncacheClip(installedClip);
  engine.currentAnimationAction=engine.mixer.clipAction(clip).play();
  installedClip=clip;
  return true;
}
function prepareSwitch(name){
  if(switchCache.has(name))return switchCache.get(name);
  const pending=api("episode",{name}).then(data=>{
    const xml=data.metadata.libero?.model_xml;
    const motion=xml&&xml===loadedXml?api("motion",{name}).catch(()=>null):null;
    return {data,motion};
  });
  switchCache.set(name,pending);
  pending.catch(()=>switchCache.delete(name));
  if(switchCache.size>4)switchCache.delete(switchCache.keys().next().value);
  return pending;
}
function isScene(){return !el("scenePanel").hidden;}
function syncScene(time=seconds(Number(el("seek").value))){
  if(sceneReady && isScene())scene.currentTime=Math.fround(time);
}
function updatePlay(){
  const ready=(!isScene()||sceneReady) && (isScene()||videos.length>0) && videos.every(v=>v.readyState>=2);
  el("play").disabled=!ready;
  if(ready && scenePlayingOnLoad){scenePlayingOnLoad=false;el("play").click();}
}
function replayCameraTarget(baseHeight){
  // Spatial and Goal use a 0.912 m robot base. Preserve their framing
  // and shift the focal point with the actual base height in other scenes.
  return "-0.12m "+(0.85+baseHeight-0.912)+"m -0.08m";
}
function recordedScene(baseHeight, description){
  const model=document.createElement("model-viewer");
  const attributes={"animation-name":"Recorded simulator states","camera-controls":"","interaction-prompt":"none",
    loading:"eager",alt:description,"interpolation-decay":"100","zoom-sensitivity":"1.5","disable-pan":"",
    "disable-tap":"","field-of-view":"30deg","min-camera-orbit":"auto 5deg 0.35m","max-camera-orbit":"auto 88deg 8m",
    "environment-image":"/assets/libero-room.hdr",exposure:"0.85","shadow-intensity":"0.28","shadow-softness":"0.9",
    "camera-target":replayCameraTarget(baseHeight),"camera-orbit":"56deg 52deg 4.6m"};
  for(const [name,value] of Object.entries(attributes))model.setAttribute(name,value);
  model.addEventListener("load",()=>{
    replayEngine(model)?.model?.traverse(node=>{
      if(/^wall_.*_visual$/.test(node.name))node.visible=false;
    });
    model.jumpCameraToGoal();
  });
  return model;
}
function mountScene(useScene){
  pause();
  el("scenePanel").hidden=!useScene;
  let baseHeight=.912;
  if(useScene){
    const xml=new DOMParser().parseFromString(episode.metadata.libero.model_xml,"application/xml");
    baseHeight=Number((xml.querySelector('body[name="robot0_base"]')?.getAttribute("pos")||"0 0 0.912").trim().split(/\s+/)[2]);
  }
  if(useScene && !scene){
    const model=recordedScene(baseHeight,"LIBERO arm and objects reconstructed from recorded simulator states");
    scene=model;
    el("sceneStatus").textContent="Loading recorded 3D scene…";
    model.addEventListener("load",()=>{
      if(scene!==model)return;
      setLoading("replay",null);
      sceneReady=true;loadedXml=episode.metadata.libero.model_xml;model.pause();syncScene();updatePlay();
      el("sceneStatus").textContent="Drag to orbit · Scroll to zoom";

    });
    model.addEventListener("error",()=>{if(scene===model){setLoading("replay",null);el("error").textContent="3D view unavailable. Check WebGL and the scene assets.";}});
    model.src="/api/scene?"+new URLSearchParams({name:el("record").value});
    el("sceneHost").replaceChildren(model);
  }
  if(useScene&&scene)scene.setAttribute("camera-target",replayCameraTarget(baseHeight));
  sample();updatePlay();

}
function followScene(now){
  if(!playing||!isScene())return;
  const r=el("seek"),end=Number(r.max),t=(now-clockOrigin)/1000;
  let i=Number(r.value);
  while(i<end && seconds(i+1)<=t)i++;
  if(i!==Number(r.value)){r.value=i;sample(false);}
  syncScene(Math.min(t,seconds(end)));
  if(i===end){pause();return;}
  animation=requestAnimationFrame(followScene);
}
function seconds(i){return Number(BigInt(episode.rows[i][0])-BigInt(episode.rows[0][0]))/1e9;}
function pause(){
  scenePlayingOnLoad=false;playing=false;cancelAnimationFrame(animation);
  videos.forEach(video=>video.pause());el("play").textContent="Play";
}
function discardScene(){
  scene=null;sceneReady=false;loadedXml=null;installedClip=null;el("sceneHost").replaceChildren();el("scenePanel").hidden=true;
}
function clearCameras(keepScene=false){
  pause();if(!keepScene)discardScene();scenePlayingOnLoad=false;el("cameras").hidden=el("telemetryTab").getAttribute("aria-selected")==="true";
  for(const video of videos){video.removeAttribute("src");video.load();}
  videos=[];el("cameras").replaceChildren();
}
async function prepareCameras(name,topics,time){
  return Promise.all(topics.filter(t=>t.startsWith("/observation/images/")).map(topic=>new Promise(resolve=>{
    const figure=document.createElement("figure"),video=document.createElement("video");
    const caption=document.createElement("figcaption"),label=({"agentview_rgb":"Scene camera","eye_in_hand_rgb":"Wrist camera"})[topic.split("/").pop()] || topic.split("/").pop().replaceAll("_"," ");
    caption.textContent=label;video.setAttribute("aria-label",label);
    video.muted=true;video.playsInline=true;video.preload="auto";
    figure.append(video,caption);
    video.onloadedmetadata=()=>{video.currentTime=time;};
    const ready=()=>{
      if(video.readyState<2||video.seeking||Math.abs(video.currentTime-time)>0.001)return;
      resolve({figure,video});
      if(videos.includes(video))updatePlay();
    };
    video.onseeked=video.oncanplay=ready;
    video.onerror=()=>{
      caption.textContent=label+" · preview unavailable";
      resolve({figure,video});
      if(videos.includes(video)){pause();updatePlay();}
    };
    video.src="/api/video?"+new URLSearchParams({name,topic});
  })));
}
function mountCameras(prepared){
  videos=prepared.map(item=>item.video);
  el("cameras").replaceChildren(...prepared.map(item=>item.figure));
  if(!videos.length)el("cameras").textContent="No camera topics stored for this recording.";
}
function followVideo(){
  if(!playing)return;
  const r=el("seek"),t=videos[0].currentTime,end=Number(r.max);
  let i=Number(r.value);
  if(seconds(i)>t)i=Number(r.min);
  while(i<end && seconds(i+1)<=t+0.0001)i++;
  if(i!==Number(r.value)){r.value=i;sample(false);}
  if(t>=seconds(end)||videos[0].ended){pause();r.value=end;sample();return;}
  syncScene(t);
  for(const v of videos.slice(1))if(Math.abs(v.currentTime-t)>0.08)v.currentTime=t;
  animation=requestAnimationFrame(followVideo);
}
el("play").onclick=async()=>{
  if(playing){pause();return;}
  const r=el("seek");if(r.value===r.max){r.value=r.min;sample();}
  const token=revision;
  playing=true;el("play").textContent="Pause";
  if(!videos.length && isScene()){
    clockOrigin=performance.now()-seconds(Number(r.value))*1000;
    animation=requestAnimationFrame(followScene);return;
  }
  try{await Promise.all(videos.map(v=>v.play()));if(token===revision)followVideo();}
  catch(e){if(token===revision){pause();el("error").textContent=e.message;}}
};
function chooseInterval(k){
  pause();active=k;
  const r=el("seek"),win=intervals[k];
  r.min=win?.start??0;r.max=win?.end??episode.rows.length-1;
  if(win)r.value=win.start;
  renderPlot();
  sample();
}
function jumpToMoment(timestamp,eventKind){
  const index=episode.rows.findIndex(row=>row[0]===timestamp);
  if(index<0)throw Error("The returned timestamp is missing from the replay.");
  pause();
  if(active>=0)chooseInterval(-1);
  el("seek").value=index;
  const signal=eventKind==="release"?"gripper":eventKind==="reward"?"reward":eventKind==="move"?"action":"position";
  if(el("signal").value!==signal){el("signal").value=signal;selectSignal();}
  sample();
}
async function selectEpisode(timestamp,eventKind){
  setLoading("replay","Opening task replay…");
  const token=++revision;pause();el("viewer").inert=true;
  el("findMoments").disabled=true;
  el("error").textContent="";el("activity").textContent=el("viewer").hidden?"Loading replay…":"";
  try{
    const [{data,motion}]=await Promise.all([prepareSwitch(el("record").value), import("/assets/model-viewer.min.js")]);
    if(token!==revision)return;
    const reuse=sceneReady && loadedXml===data.metadata.libero?.model_xml;
    const rows=data.rows,n=data.metadata.libero;
    const windows=n?JSON.parse(n.intervals_json):[];
    let initial=rows.findIndex(row=>row[0]===timestamp);
    if(typeof timestamp==="string" && initial<0)throw Error("The returned timestamp is missing from the replay.");
    const windowIndex=-1;
    if(initial<0 && rows.length)initial=0;
    const name=el("record").value;
    const [tracks,prepared]=await Promise.all([
      reuse?(motion??api("motion",{name}).catch(()=>null)):null,
      initial>=0?prepareCameras(name,data.topics,Number(BigInt(rows[initial][0])-BigInt(rows[0][0]))/1e9):[]
    ]);
    if(token!==revision){for(const {video} of prepared){video.removeAttribute("src");video.load();}return;}
    clearCameras(true);episode=data;displayedName=el("record").value;
    document.dispatchEvent(new CustomEvent("libero-recording-opened",{detail:displayedName}));
    if(!tracks || !installMotion(tracks))discardScene();
    active=-1;setMomentScope(n);
    el("viewer").hidden=false;el("activity").textContent="";
    el("task").textContent=n?.task??rows[0]?.[1]?.task??el("record").value;
    intervals=windows;
    if(!rows.length){el("viewer").hidden=true;el("activity").textContent="No synchronized telemetry in this recording.";return;}
    const range=el("seek");range.min=0;range.max=rows.length-1;
    range.value=initial;

    prepareSignals();mountCameras(prepared);chooseInterval(windowIndex);
    if(typeof timestamp==="string")jumpToMoment(timestamp,eventKind);
    mountScene(Boolean(n?.model_xml));
  }catch(e){if(token===revision){el("activity").textContent="";el("error").textContent=e.message;}}
  finally{if(token===revision){el("viewer").inert=false;if(sceneReady||el("error").textContent||el("viewer").hidden)setLoading("replay",null);}}
}
let catalog=[],momentQuery=0,displayedName=null;
const eventTypes=[
  ["lift","Object lifted","Find when a movable object rises 2 cm from a local low point. Results name the object."],
  ["lower","Object lowered","Find when a movable object descends 2 cm from a local high point. This includes controlled placement."],
  ["move","Arm movement commanded","Find the start of an arm command sustained for at least 0.15 s, with a command magnitude of at least 0.1 on one axis."],
  ["release","Gripper opened","Find the first open command after a close command."],
  ["reward","Recorded reward","Find samples with the selected reward value."]
];
const suiteNames={libero_object:"LIBERO-Object",libero_spatial:"LIBERO-Spatial",libero_goal:"LIBERO-Goal",libero_10:"LIBERO-Long",libero_90:"LIBERO-90",unassigned:"Unassigned suite"};
const compact=matchMedia("(max-width:900px)");
const selected=()=>catalog.find(r=>r.name===el("record").value);
function demoLabel(r){
  const number=Number(r.demo.replace("demo_",""));
  return r.remote?"Demo "+number+" · fetch on demand":r.native?"Demo "+number+" · imported":"LeRobot "+number+" · "+(r.cameras?r.cameras+" cameras":"telemetry only");
}
function populate(suite,task,name){
  el("suite").value=suite;
  const inSuite=catalog.filter(r=>r.suite===suite);
  const tasks=new Map(inSuite.map(r=>[r.task,r.title]));
  el("taskChoice").replaceChildren(...Array.from(tasks,([id,title])=>new Option(title,id)));
  el("taskChoice").value=tasks.has(task)?task:tasks.keys().next().value;
  el("taskDescription").textContent=tasks.get(el("taskChoice").value);
  const demos=inSuite.filter(r=>r.task===el("taskChoice").value)
    .sort((a,b)=>Number(b.native)-Number(a.native)||a.name.localeCompare(b.name,undefined,{numeric:true}));
  const record=el("record");
  record.replaceChildren(...demos.map(r=>new Option(demoLabel(r),r.name)));
  record.value=demos.some(r=>r.name===name)?name:demos[0].name;
  updateNavigation();
}
function updateNavigation(){
  const record=el("record"),i=record.selectedIndex;
  el("prevDemo").disabled=i<=0;el("nextDemo").disabled=i>=record.length-1;
  el("demoCount").textContent=(i+1)+" of "+record.length;
}
function resetResults(){
  momentQuery++;el("momentStatus").textContent="";el("momentList").replaceChildren();
}
let scopeKey="";
function setMomentScope(){
  const r=selected();if(!r)return;
  const scope=el("searchScope").value;
  const key=scope==="all"?"all":scope==="demo"?r.name:r.suite+"/"+r.task;
  const previous=el("momentEvent").value;
  const candidates=catalog.filter(x=>scope==="all"||(scope==="demo"?x.name===r.name:x.suite===r.suite&&x.task===r.task));
  const native=candidates.some(x=>x.native);
  const supported=eventTypes.filter(([id])=>native||id==="move");
  el("momentEvent").replaceChildren(...supported.map(([id,label])=>new Option(label,id)));
  if(supported.some(([id])=>id===previous))el("momentEvent").value=previous;
  if(key!==scopeKey||previous!==el("momentEvent").value)resetResults();
  scopeKey=key;describeEvent();el("findMoments").disabled=false;
}
function describeEvent(){
  const kind=el("momentEvent").value;
  const explanation=eventTypes.find(e=>e[0]===kind)?.[2]??"";
  el("eventHelp").textContent=explanation+(kind!=="move" && el("searchScope").value!=="demo"?" Uses imported native recordings.":"");
  el("rewardFilter").hidden=kind!=="reward";
}
const loadingMessages=new Map();
let loadingTimer, closingTimer;
el("importLoading").addEventListener("cancel", event => event.preventDefault());
function setLoading(kind,message){
  if(message)loadingMessages.set(kind,message);
  else loadingMessages.delete(kind);
  const text=loadingMessages.get("import")||[...loadingMessages.values()].at(-1);
  const indicator=el("importLoading");
  if(text){
    clearTimeout(closingTimer);
    indicator.querySelector("strong").textContent=text;
    if(!indicator.open && !loadingTimer){
      loadingTimer=setTimeout(()=>{
        loadingTimer=null;
        if(loadingMessages.size){indicator.hidden=false;indicator.showModal();}
      },150);
    }
  } else {
    clearTimeout(loadingTimer);loadingTimer=null;
    if(indicator.open)closingTimer=setTimeout(()=>{
      if(!loadingMessages.size){indicator.close();indicator.hidden=true;}
    },0);
  }
}
let openingRemote=0;
async function openRecording(timestamp,eventKind){
  updateNavigation();const r=selected();if(!r)return;
  const opening=++openingRemote;
  setLoading("import",r.remote?"Fetching demo and importing into Mosaico…":null);
  if(r.remote)el("error").textContent="";
  if(r.remote){
    try{
      el("status").textContent="Fetching demo and importing into Mosaico…";
      const response=await fetch("/api/import",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({suite:r.suite,task:r.task,demo:r.demo})});
      const result=await response.json();
      if(!response.ok)throw Error(result.error);
      if(opening!==openingRemote)return;
      const data=await api("library",{});
      if(opening!==openingRemote)return;
      for(const imported of data.recordings){
        catalog=catalog.filter(x=>!(x.remote&&x.suite===imported.suite&&x.task===imported.task&&x.demo===imported.demo));
        if(!catalog.some(x=>x.name===imported.name))catalog.push(imported);
      }
      populate(r.suite,r.task,result.name);
      el("status").textContent="● Connected";
      return openRecording(timestamp,eventKind);
    }catch(error){if(opening===openingRemote){el("error").textContent=error.message;el("status").textContent="Import failed · select demo to retry";}return;}
    finally{if(opening===openingRemote)setLoading("import",null);}
  }
  if(document.body.dataset.workspace==="replay"){
    const route=new URL(location.href);
    route.searchParams.set("workspace","replay");
    route.searchParams.set("demo",r.name);
    history.replaceState(null,"",route);
  }
  return selectEpisode(timestamp,eventKind);
}
el("suite").onchange=()=>{populate(el("suite").value);openRecording();};
el("taskChoice").onchange=()=>{populate(el("suite").value,el("taskChoice").value);openRecording();};
el("record").onchange=()=>openRecording();
for(const [button,delta] of [["prevDemo",-1],["nextDemo",1]])el(button).onclick=()=>{
  el("record").selectedIndex+=delta;openRecording();
};
el("searchScope").onchange=setMomentScope;
el("momentEvent").onchange=()=>{resetResults();describeEvent();};
el("rewardValue").oninput=resetResults;
el("momentForm").onsubmit=async event=>{
  event.preventDefault();resetResults();
  const token=momentQuery,r=selected(),scope=el("searchScope").value,kind=el("momentEvent").value;
  if(!r)return;
  const status=el("momentStatus"),list=el("momentList");
  status.textContent="Finding moments…";
  try{
    const native=catalog.find(x=>x.native&&x.suite===r.suite&&x.task===r.task);
    const rows=await api("moments",{scope,name:r.name,task:native?.title??r.title,bddl:native?.bddl??"",suite:r.suite,taskKey:r.task,event:kind,reward:el("rewardValue").value||1});
    if(token!==momentQuery)return;
    rows.sort((a,b)=>a.name.localeCompare(b.name,undefined,{numeric:true})||Number(BigInt(a.timestamp)-BigInt(b.timestamp)));
    const demoCount=new Set(rows.map(x=>x.name)).size;
    status.textContent=rows.length?rows.length+" "+(rows.length===1?"moment":"moments")+" in "+demoCount+(demoCount===1?" demo":" demos"):"No matching moments in this selection.";
    let offset=0;
    function more(){
      for(const row of rows.slice(offset,offset+8)){
        const dest=catalog.find(x=>x.name===row.name);if(!dest)continue;
        const btn=document.createElement("button"),label=document.createElement("span"),time=document.createElement("strong");
        label.textContent=[scope==="all"?dest.title:"",scope==="demo"?"":demoLabel(dest),row.object||""].filter(Boolean).join(" · ")||el("momentEvent").selectedOptions[0].text;
        time.textContent=(Number(row.timestamp)/1e9).toFixed(3)+" s";btn.append(label,time);
        let timer;btn.onpointerenter=()=>{if(dest.name!==displayedName)timer=setTimeout(()=>prepareSwitch(dest.name).catch(()=>{}),150);};btn.onpointerleave=()=>clearTimeout(timer);
        btn.onclick=()=>{
          if(compact.matches)el("library").open=false;
          if(dest.name===displayedName&&!el("viewer").inert){jumpToMoment(row.timestamp,kind);return;}
          populate(dest.suite,dest.task,dest.name);openRecording(row.timestamp,kind);
        };list.append(btn);
      }
      offset+=8;
      if(offset<rows.length){const b=document.createElement("button");b.textContent="Show more";b.onclick=()=>{b.remove();more();};list.append(b);}
    }
    more();
    if(compact.matches && el("library").open)status.scrollIntoView({block:"nearest"});
  }catch(e){if(token===momentQuery)status.textContent=e.message;}
};
el("seek").oninput=()=>{pause();sample();};
for(const [id,d] of [["prev",-1],["next",1]])el(id).onclick=()=>{pause();el("seek").value=Number(el("seek").value)+d;sample();};
el("library").open=!compact.matches;
compact.addEventListener("change",e=>{el("library").open=!e.matches;});
let libraryReady;
function initLibrary(archive){
  if(libraryReady)return libraryReady;
  libraryReady=(async()=>{
    const data=archive||await api("library",{});
    catalog=data.recordings.slice();
    if(!catalog.length){el("activity").textContent="Tasks are importing into Mosaico. Refresh shortly.";return;}
    const suites=[...new Set([...data.suites,...catalog.map(r=>r.suite)])];
    el("suite").replaceChildren(...suites.map(id=>{
      const present=catalog.some(r=>r.suite===id);
      const opt=new Option((suiteNames[id]||id)+(present?"":" · not imported"),id);
      opt.disabled=!present;return opt;
    }));
    const params=new URLSearchParams(location.search);
    const legacy=(params.get("task")||params.get("term")||"").toLowerCase();
    const matches=catalog.filter(r=>r.title.toLowerCase().includes(legacy));
    const start=catalog.find(r=>r.name===params.get("demo"))||
      matches.find(r=>r.native&&r.demo===(params.get("flagged")==="1"?"demo_16":"demo_0"))||matches[0]||catalog.find(r=>r.native)||catalog[0];
    populate(start.suite,start.task,start.name);
    el("status").textContent="● Connected";
  })().catch(e=>{libraryReady=null;el("error").textContent=e.message;el("status").textContent="Connection error";throw e;});
  return libraryReady;
}
const studioParams = new URLSearchParams(location.search), studioRoute = studioParams.get("workspace");
const implicitReplay = !studioRoute && (studioParams.has("demo") ||
  !["preset", "suite", "within", "recording"].some(key => studioParams.has(key)));
document.body.dataset.workspace = ["groups","collections"].includes(studioRoute) ? "groups" :
  studioRoute === "policy" ? "policy" :
  studioRoute === "replay" || implicitReplay ? "replay" : "query";

function switchInspector(showTelemetry){
  el("cameras").hidden=showTelemetry;
  el("inspector").hidden=!showTelemetry;
  el("cameraTab").setAttribute("aria-selected",String(!showTelemetry));
  el("telemetryTab").setAttribute("aria-selected",String(showTelemetry));
}
el("cameraTab").onclick=()=>switchInspector(false);
el("telemetryTab").onclick=()=>switchInspector(true);


const inspectorPanel=el("cameraPanel");
const resizeHandle=el("inspectorResize");
const moveHandle=el("inspectorMove");
let panelGesture=null;

function sizeInspector(width,height){
  const parent=inspectorPanel.offsetParent.getBoundingClientRect();
  const box=inspectorPanel.getBoundingClientRect();
  const availableWidth=box.right-parent.left-8;
  const availableHeight=parent.bottom-box.top-8;
  const w=Math.max(160,Math.min(availableWidth,width));
  const h=Math.max(180,Math.min(availableHeight,height));
  inspectorPanel.style.width=w+"px";
  inspectorPanel.style.height=h+"px";
  document.body.style.setProperty("--camera-width",w+"px");
  resizeHandle.setAttribute("aria-valuenow",String(Math.round(w)));
}
for(const handle of [resizeHandle]){
  handle.onpointerdown=event=>{
    if(event.button!==0)return;
    if(handle===resizeHandle)event.preventDefault();
    const box=inspectorPanel.getBoundingClientRect();
    const parent=inspectorPanel.offsetParent.getBoundingClientRect();
    panelGesture={x:event.clientX,y:event.clientY,left:box.left-parent.left,top:box.top-parent.top,width:box.width,height:box.height};

    handle.setPointerCapture(event.pointerId);
    document.body.classList.add("resizing-inspector");
  };
  handle.onpointermove=event=>{
    if(!panelGesture||!handle.hasPointerCapture(event.pointerId))return;
    const dx=event.clientX-panelGesture.x,dy=event.clientY-panelGesture.y;
    sizeInspector(panelGesture.width-dx,panelGesture.height+dy);
  };
  handle.onpointerup=event=>{
    if(handle.hasPointerCapture(event.pointerId))handle.releasePointerCapture(event.pointerId);
  };
  handle.onlostpointercapture=()=>{
    panelGesture=null;
    document.body.classList.remove("resizing-inspector");
  };
}
resizeHandle.onkeydown=event=>{
  const directions={ArrowLeft:[-20,0],ArrowRight:[20,0],ArrowUp:[0,-20],ArrowDown:[0,20]};
  const delta=directions[event.key];if(!delta)return;
  event.preventDefault();
  const box=inspectorPanel.getBoundingClientRect();
  sizeInspector(box.width+delta[0],box.height+delta[1]);
};


let remoteTaskRevision=0;
async function loadRemoteTask(){
  const revision=++remoteTaskRevision,suite=el("suite").value,task=el("taskChoice").value,name=el("record").value;
  try{
    const alreadyImported=selected()&&!selected().remote;
    openRecording();
    setLoading("demos","Reading available demonstrations…");
    const demos=await api("remote_demos",{suite,task});
    if(revision!==remoteTaskRevision)return;
    for(const demo of demos){
      if(!catalog.some(r=>r.suite===suite&&r.task===task&&r.demo===demo&&!r.remote)
          &&!catalog.some(r=>r.remote&&r.suite===suite&&r.task===task&&r.demo===demo))
        catalog.push({suite,task,title:el("taskDescription").textContent,name:"remote:"+suite+":"+task+":"+demo,demo,remote:true,native:false});
    }
    populate(suite,task,el("record").value);
  }catch(error){if(revision===remoteTaskRevision){el("error").textContent=error.message;el("status").textContent="Source unavailable";}}
  finally{if(revision===remoteTaskRevision)setLoading("demos",null);}
}
