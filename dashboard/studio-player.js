import { button, cameraLabel, element, loading, seconds } from "./studio-ui.js";

let active;
export function stopMomentPlayer() { active?.(); }
document.addEventListener("visibilitychange", () => { if(document.hidden)stopMomentPlayer(); });
window.addEventListener("pagehide", stopMomentPlayer);

// MP4 presentation time is relative to the first source timestamp (video.py).
function seekCamera(video, time, signal) {
  return new Promise((resolve,reject) => {
    const events = ["loadedmetadata","loadeddata","seeked","canplay"];
    let positioned = false;
    const timer = setTimeout(()=>finish(Error("Camera preview timed out.")),20000);
    function finish(error) {
      clearTimeout(timer);
      for(const event of events)video.removeEventListener(event,ready);
      video.removeEventListener("error",failed);signal.removeEventListener("abort",cancel);
      if(error)reject(error);else resolve();
    }
    function failed() { finish(Error("Camera preview unavailable.")); }
    function cancel() { finish(new DOMException("Preview closed","AbortError")); }
    function ready() {
      if(video.readyState<1)return;
      if(!positioned){
        positioned=true;
        if(Math.abs(video.currentTime-time)>.001)video.currentTime=time;
      }
      if(video.readyState>=2 && !video.seeking && Math.abs(video.currentTime-time)<.01)finish();
    }
    for(const event of events)video.addEventListener(event,ready);
    video.addEventListener("error",failed);signal.addEventListener("abort",cancel,{once:true});
    if(signal.aborted)cancel();else if(video.error)failed();else ready();
  });
}

export function addMomentPlayer(actions, frames, cursors, record, win, data) {
  const views = [...frames.children].map(figure=>({
    figure, poster:figure.querySelector("img"), caption:figure.querySelector("time"), video:null
  }));
  if(!views.length)return;
  const origin=seconds(record.start_ns || "0"), fps=record.fps;
  const from=seconds(data.context_start_ns), to=seconds(data.context_end_ns);
  const start=seconds(win.start_ns), end=seconds(win.end_ns);
  const first=Math.ceil((from-origin)*fps-1e-6)/fps;
  const last=(Math.ceil((to-origin)*fps-1e-6)-1)/fps;
  const rate=end-start<=.151 ? .5 : 1;
  const toggle=button("Play moment",play,"accent moment-play");
  toggle.title="Play the recorded cameras with up to 0.75 s of surrounding context";
  const phase=element("span","moment-phase");
  actions.prepend(toggle);actions.append(phase);
  let controller, animation, playing=false, ended=false, lastSample=-1;

  function draw(time) {
    const sample=Math.round(time*fps);
    if(sample===lastSample)return;
    lastSample=sample;
    const stamp=origin+sample/fps;
    const inside=stamp>=start-1e-8 && stamp<end-1e-8;
    phase.dataset.inside=String(inside);
    phase.textContent=(inside?"In interval":stamp<start?"Before interval":"After interval")+(rate===.5?" · ½ speed":"");
    for(const view of views)view.caption.textContent=stamp.toFixed(2)+" s";
    for(const setCursor of cursors)setCursor(stamp);
  }
  function pausePlayback() {
    playing=false;cancelAnimationFrame(animation);
    for(const {video} of views)video?.pause();
    toggle.textContent=ended?"Play again":"Resume";toggle.dataset.playing="false";
  }
  function release() {
    controller?.abort();controller=null;pausePlayback();
    for(const view of views){
      if(!view.video)continue;
      view.video.removeAttribute("src");view.video.load();view.video.remove();view.video=null;
      view.poster.hidden=false;view.caption.textContent=view.figure.dataset.stamp;
    }
    for(const setCursor of cursors)setCursor(null);
    phase.textContent="";phase.removeAttribute("data-inside");toggle.textContent="Play moment";toggle.disabled=false;
    ended=false;lastSample=-1;if(active===release)active=null;
  }
  function follow() {
    if(!playing)return;
    const lead=views[0].video;
    if(lead.ended || lead.currentTime>=last+1/fps-.001){
      ended=true;pausePlayback();
      for(const {video} of views)video.currentTime=last;
      draw(last);return;
    }
    for(const {video} of views.slice(1)){
      if(!video.seeking && Math.abs(video.currentTime-lead.currentTime)>1/fps)video.currentTime=lead.currentTime;
    }
    draw(Math.min(last,Math.floor(lead.currentTime*fps+1e-5)/fps));
    animation=requestAnimationFrame(follow);
  }
  async function play() {
    if(playing){pausePlayback();return;}
    if(active!==release){stopMomentPlayer();active=release;}
    controller??=new AbortController();
    const {signal}=controller;
    toggle.disabled=true;
    try{
      await loading("Preparing synchronized camera previews…",async()=>{
        const fresh=!views[0].video;
        for(const view of views){
          if(view.video)continue;
          const v=element("video");
          v.muted=true;v.playsInline=true;v.preload="auto";v.hidden=true;
          v.setAttribute("aria-label",cameraLabel(view.figure.dataset.topic));v.defaultPlaybackRate=rate;v.playbackRate=rate;
          view.video=v;view.poster.after(v);
          v.addEventListener("error",()=>{
            if(view.video===v){release();phase.textContent="Camera preview unavailable. Press Play moment to retry.";}
          },{once:true});
          v.src="/api/video?"+new URLSearchParams({name:record.name,topic:view.figure.dataset.topic});
        }
        if(fresh || ended)await Promise.all(views.map(v=>seekCamera(v.video,first,signal)));
        if(signal.aborted)return;
        await Promise.all(views.map(v=>v.video.play()));
        if(signal.aborted)return;
        for(const view of views){view.poster.hidden=true;view.video.hidden=false;}
        ended=false;playing=true;toggle.textContent="Pause";toggle.dataset.playing="true";follow();
      });
    }catch(error){
      if(!signal.aborted){release();phase.textContent=error.message;}
    }finally{if(!signal.aborted)toggle.disabled=false;}
  }
}
