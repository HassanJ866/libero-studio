import { $, seconds, interval, plural, titleCase, suiteName, element, button, suiteTag, emptyPanel, loading, download } from "./studio-ui.js";
import { renderEvidence, openStreams } from "./studio-evidence.js";
import { stopMomentPlayer } from "./studio-player.js";

function membersOf(store, group) {
  if (!group) return [];
  const indexed = new Map(store.items.map(item => [item.id, item]));
  return group.clip_ids.filter(id => indexed.has(id)).map(id => ({...indexed.get(id), ...group.origins?.[id]}));
}
function coverage(items) {
  const byRecording = new Map();
  for (const item of items) {
    if (!byRecording.has(item.name)) byRecording.set(item.name, []);
    byRecording.get(item.name).push([seconds(item.start_ns), seconds(item.end_ns)]);
  }
  let total = 0;
  for (const spans of byRecording.values()) {
    let end = -Infinity;
    for (const [a,b] of spans.sort((a,b)=>a[0]-b[0])) {
      total += Math.max(0, b - Math.max(a, end)); end = Math.max(end,b);
    }
  }
  return total;
}
const statuses = {all:"All clips", pending:"To review", keep:"Kept", exclude:"Excluded"};
function sampleCovers(items, lookup) {
  const records = [...new Map(items.map(item => [item.name, lookup(item.name)])).values()].filter(r=>r?.thumbnail);
  const suites = new Set();
  const first = records.filter(r => !suites.has(r.suite) && suites.add(r.suite));
  return [...first, ...records.filter(r=>!first.includes(r))].slice(0,4);
}

class GroupDesk {
  constructor(app) {
    this.app = app;
    this.active = new URLSearchParams(location.search).get("group");
    this.filter = "auto";
    this.queue = null;
    this.message = "";
    this.busy = false;
  }
  get group() { return this.app.store().groups.find(g => !g.archived && g.id === this.active); }
  select(id) {
    this.active = id;
    this.filter = "auto"; this.queue = null; this.message = "";
    this.render();
  }
  render() {
    stopMomentPlayer();
    const store = this.app.store(), groups = store.groups.filter(g=>!g.archived);
    if (!groups.some(g=>g.id === this.active)) this.active = groups[0]?.id;
    const url = new URL(location.href);
    if (document.body.dataset.workspace === "groups") {
      if (this.active) url.searchParams.set("group", this.active); else url.searchParams.delete("group");
      history.replaceState(null,"",url);
    }
    $("libraryCount").textContent = groups.length;
    const list = $("groupList"); list.replaceChildren();
    for (const g of groups) {
      const items = membersOf(store,g), chosen = button("",()=>this.select(g.id),"library-item");
      chosen.setAttribute("aria-pressed",String(g.id === this.active));
      const icon = element("span","folder-mark"); icon.setAttribute("aria-hidden","true");
      const text = element("span","library-text");
      const pending=items.filter(i=>!g.reviews?.[i.id]).length;
      const included=items.filter(i=>g.reviews?.[i.id]!=="exclude").length;
      text.append(element("strong","",g.title), element("small","", `${plural(items.length,"clip")} · ${pending ? pending+" to review" : included ? "Ready to export" : "All excluded"}`));
      chosen.append(icon,text); list.append(chosen);
    }
    const detail = $("groupDetail");
    if (!groups.length) {
      list.append(element("p","field-help","No saved groups"));
      detail.replaceChildren(emptyPanel("Create your first group","Select intervals in Search, then open Selection to save them together.",button("Open Search",this.app.openQuery,"accent"))); return;
    }
    if (this.queue && this.queue.groupId === this.active) this.renderReview();
    else this.renderOverview();
  }
  renderOverview() {
    const group = this.group, items = membersOf(this.app.store(),group);
    const status = item => group.reviews?.[item.id] || "pending";
    const included = items.filter(i=>status(i)!=="exclude"), pending = items.filter(i=>status(i)==="pending");
    const root = $("groupDetail"); root.replaceChildren();
    const intro = element("div","group-intro");
    const cover = element("div","cover-strip");
    for (const r of sampleCovers(items,this.app.record)) {
      const figure = element("figure"); const img = element("img");
      img.src = r.thumbnail; img.alt = `Recording cover for ${r.title}`;
      figure.title = titleCase(r.title); figure.append(img, element("figcaption","",suiteName(r.suite))); cover.append(figure);
    }
    const copy = element("div","group-title");
    copy.append(element("h2","",group.title));
    if (group.description) copy.append(element("p","",group.description));
    const stats = element("div","group-stats");
    for (const [value,label] of [[included.length,"Included clips"],[new Set(included.map(i=>i.name)).size,"Recordings"],[`${coverage(included).toFixed(2)} s`,"Time covered"]]) {
      const stat=element("div"); stat.append(element("strong","",value),element("span","",label)); stats.append(stat);
    }
    copy.append(stats); intro.append(copy); if (cover.childElementCount) intro.append(cover);
    const actions = element("div","group-operations");
    const review = button(pending.length ? `Review next (${pending.length})` : "Inspect clips",()=>this.startReview(pending.length?pending:items,0),pending.length || !included.length ? "review-primary" : "");
    review.disabled = !items.length;
    const refine = button("Query these clips",()=>this.app.refine(group.id));
    const exp = button(`Export ${plural(included.length,"clip")}`,()=>this.export(group,included),!pending.length && included.length ? "review-primary" : "");
    exp.disabled = refine.disabled = !included.length;
    if (pending.length || !included.length) actions.append(review,refine,exp);
    else actions.append(exp,review,refine);
    const tools = element("section","members-section");
    const head = element("div","members-head");
    head.append(element("h3","",pending.length ? "Review queue" : "Clips"));
    tools.append(head);
    const filter=this.filter==="auto"?(pending.length?"pending":"all"):this.filter;
    const tabs=element("div","status-filters");
    for (const [key,label] of Object.entries(statuses)) {
      const n=key==="all"?items.length:items.filter(i=>status(i)===key).length;
      const tab=button(`${label} ${n}`,()=>{this.filter=key;this.renderOverview();});
      tab.setAttribute("aria-pressed",String(filter===key)); tabs.append(tab);
    }
    tools.append(tabs);
    const visible=items.filter(i=>filter==="all"||status(i)===filter);
    if (!visible.length) {
      const message = filter==="pending" ? "Every clip has a review decision." : "No clips in this review state.";
      tools.append(element("p","quiet-empty",message));
    }
const byRecording = new Map();
    for (const clip of visible) {
      if (!byRecording.has(clip.name)) byRecording.set(clip.name, []);
      byRecording.get(clip.name).push(clip);
    }
    const startOf = clip => seconds(clip.match_start_ns || clip.start_ns);
    const ordered = [...byRecording.values()].flatMap(clips => clips.sort((a,b) => startOf(a)-startOf(b)));
    for (const [name, clips] of byRecording) {
      const r = this.app.record(name), section = element("section","recording-members");
      const heading = element("div","member-recording");
      if (r.thumbnail) {
        const img=element("img"); img.src=r.thumbnail; img.alt=""; img.loading="lazy";
        heading.append(img);
      }
      const title=element("div"); title.append(suiteTag(r.suite),element("h4","",titleCase(r.title)));
      heading.append(title); section.append(heading);
      for (const [index, item] of clips.entries()) {
        const decision = status(item), row = element("div","member-row");
        const open = button("", () => this.startReview(ordered, ordered.indexOf(item)), "member-open");
        const label = this.app.eventLabel(item);
        const match={start_ns:item.match_start_ns||item.start_ns,end_ns:item.match_end_ns||item.end_ns};
        const singleSample=seconds(match.end_ns)-seconds(match.start_ns)<=1/r.fps+1e-9;
        const when=singleSample?`At ${seconds(match.start_ns).toFixed(2)} s`:interval(match);
        open.setAttribute("aria-label", `Inspect ${label} in ${r.title}, ${when}`);
        const text = element("span","member-text");
        const previous=clips[index-1], after=previous?.query?.conditions?.[0]?.field==="lift" ? "after lift" : "after previous match";
        const timing=index ? ` · ${(startOf(item)-startOf(previous)).toFixed(2)} s ${after}` : "";
        text.append(element("strong","",label),element("small","",when+timing));
        open.append(text); row.append(open,element("span",`review-status ${decision}`,statuses[decision]));
        if (decision === "exclude") row.append(button("Restore",async()=>{
          try{await this.app.mutate({operation:"review",id:group.id,clip_id:item.id,decision:"reset"},"Restoring clip…");this.render();}
          catch(e){this.feedback(e.message);}
        },"text-button"));
        section.append(row);
      }
      tools.append(section);
    }

    const foot = element("div","group-foot");
    foot.append(element("p","field-help","Kept clips and clips awaiting review are included in queries and exports."));
    root.append(intro,actions,tools,foot,element("p","group-message",this.message));
    root.lastElementChild.setAttribute("role","status");
  }
  feedback(text) {
    this.message=text;
    const p=$("groupDetail").querySelector(".group-message"); if(p)p.textContent=text;
  }
  async export(group, included) {
    try {
      const blob=await loading("Reading and verifying the included clips…",async()=>{
        const r=await fetch("/api/group-export?"+new URLSearchParams({id:group.id}));
        if(!r.ok)throw Error((await r.json()).error||r.statusText);
        return r.blob();
      });
      download(`mosaico-group-${group.id}.zip`,blob);
      this.feedback(`Exported ${plural(included.length,"clip")} with stream data, manifests and checksums.`);
    } catch(e){this.feedback(e.message);}
  }
  startReview(items,index) {
    if(!items.length)return;
    this.queue={groupId:this.active,ids:items.map(i=>i.id),index};
    this.message="";this.renderReview();
    $("showcase").scrollTop=0;
  }
  current() {
    return membersOf(this.app.store(),this.group).find(i=>i.id===this.queue?.ids[this.queue.index]);
  }
  renderReview() {
    const group=this.group, q=this.queue, item=this.current();
    if(!item){this.queue=null;this.renderOverview();return;}
    const root=$("groupDetail"), top=element("div","review-controls");
    const back=button("‹ Group overview",()=>{this.queue=null;this.renderOverview();},"text-button");
    const status=group.reviews?.[item.id]||"pending";
    top.append(back, element("span",`review-status ${status}`,statuses[status]));
    const decisions=element("div","action-row");
    decisions.append(button("Exclude & next",()=>this.decide("exclude")),button("Keep & next",()=>this.decide("keep"),"review-primary"));
    top.append(decisions);
    const detail=element("div"); root.replaceChildren(top,detail,element("p","group-message",this.message));
    const win={...item,start_ns:item.match_start_ns||item.start_ns,end_ns:item.match_end_ns||item.end_ns};
    const record=this.app.record(item.name);
    const jump=delta=>()=>{q.index+=delta;this.renderReview();};
    renderEvidence(detail,{record,win,query:item.query,label:`Clip ${q.index+1} of ${q.ids.length}`,
      note:interval(win)!==interval(item)?`Saved with context ${interval(item)}`:"",
      previous:q.index?jump(-1):null,next:q.index+1<q.ids.length?jump(1):null,
      onReplay:ts=>this.app.replay(record,item,"groups",ts),
      onStreams:()=>openStreams(record,item,item.query,this.app.add)});
  }
  async decide(decision,fromReplay=false) {
    const q=this.queue, item=this.current();
    if(!q||!item||this.busy)return;
    this.busy=true;
    try{
      await this.app.mutate({operation:"review",id:q.groupId,clip_id:item.id,decision},"Saving review decision…");
      if(this.queue!==q)return;
      q.index++;
      if(q.index>=q.ids.length){
        this.queue=null;this.filter="auto";this.message=`Reviewed ${plural(q.ids.length,"clip")}.`;
        if(fromReplay)await this.app.openGroups();else this.render();
      }else if(fromReplay){
        const next=this.current();await this.app.replay(this.app.record(next.name),next,"groups");
      }else this.render();
    }catch(e){if(fromReplay)$("replayOrigin").textContent=e.message;else this.feedback(e.message);}
    finally{this.busy=false;}
  }
}
export { GroupDesk, membersOf };
