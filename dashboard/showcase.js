import { $, interval, plural, suiteName, suiteOrder, titleCase, momentKey, conditionText, conditionSummary, element, button, suiteTag, emptyPanel, jsonRequest, workbench, download, showError, openDialog } from "./studio-ui.js";
import { renderEvidence, openStreams, rememberEvidence } from "./studio-evidence.js";
import { stopMomentPlayer } from "./studio-player.js";
import { GroupDesk, membersOf } from "./studio-groups.js";
import { PolicyDesk } from "./studio-policy.js";

const saved = {items:[], groups:[]};
const state = {data:null, ready:null, mode:"", query:null, result:null, activeKey:null, multi:false, selection:new Map(), searchVersion:0, scopeChanged:false, replayOrigin:null, replayName:null};
const records = new Map();
const studioTitle = document.title;
const policyDesk = new PolicyDesk();
const searchCache = new Map();
const pendingSearches = new Map();
let customQuery, resultSuite = "";
const phone = matchMedia("(max-width: 780px)");
const draftKey = "mosaico.libero.selection.v2";
let editor, draftSettings = {}, groupVersion = 0;
try {
  const draft = JSON.parse(sessionStorage.getItem(draftKey) || "{}");
  for (const w of (draft.windows || []).slice(0,100)) state.selection.set(momentKey(w),w);
  draftSettings = draft.settings || {};
} catch { /* A fresh tab can always start a new selection. */ }

function persistSelection() {
  try { sessionStorage.setItem(draftKey, JSON.stringify({windows:[...state.selection.values()],settings:draftSettings})); }
  catch { /* Selection remains available in this tab when storage is unavailable. */ }
}
const groupDesk = new GroupDesk({
  store:()=>saved, record:name=>records.get(name), mutate:mutateGroup, replay:replayInterval,
  eventLabel:item=>item.query?.conditions?.length ? item.query.conditions.map(c=>conditionSummary(c,state.data.fields)).join(" + ") : "Saved clip",
  openQuery:()=>navigate("query"), openGroups:()=>navigate("groups"), refine:id=>openEditor(id), add:addSelection
});
function applyStore(data) {
  const id=state.query?.group_id;
  const previous = id && includedItems(id).map(i=>i.id).join(",");
  saved.items = data.items; saved.groups = data.groups || [];
  if(id && previous !== includedItems(id).map(i=>i.id).join(",")) state.scopeChanged=true;
  $("collectionCount").textContent = saved.groups.filter(g=>!g.archived).length;
  $("collectionCount").hidden = false;
}
async function refreshGroups() {
  const ticket=++groupVersion;
  const data=await jsonRequest("/api/groups",null,"Reading saved groups…");
  if(ticket===groupVersion) applyStore(data);
}
async function mutateGroup(body,message) {
  const data=await jsonRequest("/api/groups",body,message);
  groupVersion++; applyStore(data.data);
  return data;
}
function applyCatalog(data) {
  records.clear();
  state.data=data;data.recordings.forEach(r=>records.set(r.name,r));
  $("editQuery").disabled=$("editScope").disabled=false;
  $("archiveSummary").textContent=`${plural(records.size,"recording")} across ${plural(data.suites.length,"LIBERO suite")}`;
  $("status").textContent="● Connected";
  for(const [key,w] of state.selection)if(!records.has(w.name))state.selection.delete(key);
  buildPresetTabs();
  renderSelection();
}
function ensureData() {
  if(!state.ready){
    const params=new URLSearchParams(location.search);
    const initial=state.mode==="query" && !["within","suite","recording"].some(key=>params.has(key));
    const preset=params.get("preset")||"raised_open";
    const options=initial?{initial_preset:preset,include_preview:!phone.matches}:{};
    state.ready=Promise.all([workbench("catalog",options),refreshGroups()]).then(([response])=>{
      const {initial:first,...archive}=response;
      applyCatalog(archive);
      if(first)rememberResult(configFor(archive.presets.find(p=>p.id===preset)),first);
    }).catch(e=>{state.ready=null;throw e;});
  }
  return state.ready;
}
function configFor(preset, scope = {}) {
  return {suite:scope.suite||"",name:scope.name||"",group_id:scope.group_id||"",conditions:structuredClone(preset.conditions),minimum:preset.minimum,gap:0.051};
}
function conditionsKey(conditions) {
  return conditions.map(c=>[c.field,c.op||"eq",c.value,c.aggregate||""]);
}
function presetFor(query) {
  if(!query?.conditions || (query.gap??.051)!==.051)return;
  const key=JSON.stringify(conditionsKey(query.conditions));
  return state.data?.presets.find(p=>p.minimum===query.minimum && JSON.stringify(conditionsKey(p.conditions))===key);
}
function initialQuery() {
  const params=new URLSearchParams(location.search), presets=state.data.presets;
  const p=presets.find(p=>p.id===params.get("preset"))||presets.find(p=>p.id==="raised_open");
  return configFor(p,{suite:params.get("suite"),name:params.get("recording"),group_id:params.get("within")});
}
function queryLocation(query) {
  const url=new URL(location.href), preset=presetFor(query);
  for(const [key,value] of Object.entries({preset:preset?.id,suite:query.suite,recording:query.name,within:query.group_id})){
    if(value && preset)url.searchParams.set(key,value);else url.searchParams.delete(key);
  }
  history.replaceState(null,"",url);
}
function searchKey(q) {
  return JSON.stringify([q.suite,q.name,q.group_id,conditionsKey(q.conditions),q.minimum,q.gap]);
}
function rememberResult(query,response) {
  const {preview,...result}=response;
  const first=result.windows[0], record=first && records.get(first.name);
  if(preview && record)rememberEvidence(record,first,query,preview);
  if(!query.group_id){
    const key=searchKey(query);
    searchCache.delete(key);
    if(searchCache.size>=32)searchCache.delete(searchCache.keys().next().value);
    searchCache.set(key,{result,expires:performance.now()+60_000});
  }
  return result;
}
async function readMatches(query) {
  const key=searchKey(query), cached=searchCache.get(key);
  if(cached?.expires>performance.now())return cached.result;
  if(!pendingSearches.has(key)){
    const request=workbench("search",{...query,include_preview:!phone.matches}).then(async response=>{
      if(response.revision!==state.data.revision){
        searchCache.clear();
        applyCatalog(await workbench("catalog"));
      }
      return rememberResult(query,response);
    }).finally(()=>pendingSearches.delete(key));
    pendingSearches.set(key,request);
  }
  return pendingSearches.get(key);
}
function queryTitle(query) {
  if(!query)return "Manually selected interval";
  const preset=presetFor(query); if(preset)return preset.title;
  if(query.conditions?.length===1)return conditionText(query.conditions[0],state.data.fields);
  return query.conditions?.length ? `Custom query with ${plural(query.conditions.length,"condition")}` : "Manually selected interval";
}
function scopeName(query) {
  const group=saved.groups.find(g=>g.id===query?.group_id);
  return [group?.title,query?.suite?`LIBERO-${suiteName(query.suite)}`:"",records.get(query?.name)?.title].filter(Boolean).join(" / ") || "All recordings";
}
async function navigate(mode, {replayReady=false,skipDefault=false,storeCurrent=false}={}) {
  const oldMode=state.mode;
  if(oldMode==="policy" && mode!=="policy")policyDesk.leave();
  if(oldMode!==mode)stopMomentPlayer();
  if(mode!=="replay")pause();
  state.mode=mode;document.body.dataset.workspace=mode;
  const workspaceTitle = {query:"Search", policy:"Policies"}[mode];
  document.title = workspaceTitle ? workspaceTitle + " · " + studioTitle : studioTitle;
  $("showcase").hidden=mode==="replay";$("queryWorkspace").hidden=mode!=="query";$("groupsWorkspace").hidden=mode!=="groups";
  $("policyWorkspace").hidden=mode!=="policy";
  if(mode==="policy")$("selectionBar").hidden=true;
  $("replayReturn").hidden=true;
  for(const b of document.querySelectorAll(".studio-nav button"))b.setAttribute("aria-pressed",String(b.dataset.workspace===mode));
  const url=new URL(location.href);
  url.searchParams.set("workspace",mode);if(mode!=="groups")url.searchParams.delete("group");
  if(mode!=="replay")url.searchParams.delete("demo");
  if(mode!=="policy")url.searchParams.delete("run");
  if(mode==="replay" && displayedName)url.searchParams.set("demo",displayedName);
  if(mode!=="query")for(const key of ["preset","suite","within","recording"])url.searchParams.delete(key);
  history.replaceState(null,"",url);
  if(oldMode!==mode)$("showcase").scrollTop=0;
  showError();
  try {
    if(mode==="policy"){await policyDesk.open();return;}
    if(mode==="replay"){
      await initLibrary(state.data);
      if(state.mode===mode&&!replayReady&&catalog.length&&!episode)await openRecording();
      return;
    }
    const alreadyReady=Boolean(state.data);
    await ensureData();if(state.mode!==mode)return;
    if(mode==="groups"){
      if(alreadyReady && oldMode!==mode && !storeCurrent)await refreshGroups();
      if(state.mode===mode) groupDesk.render();
    }else if(state.scopeChanged&&!skipDefault){
      await runSearch(state.query);
    }else if(!state.result&&!skipDefault){
      await runSearch(initialQuery());
    }else if(!skipDefault){
      queryLocation(state.query);
      if(!phone.matches||$("queryWorkspace").dataset.pane==="detail") await showCurrent();
    }
    renderSelection();
  } catch(e){
    showError(e.message);
    $("workError").append(button("Retry",()=>navigate(state.mode),"text-button"));
  }
}

function paintQuery() {
  const q=state.query,r=state.result;
  if(!q||!r)return;
  const topics=new Set(q.conditions.filter(c=>!c.aggregate).map(c=>state.data.fields.find(f=>f.id===c.field)?.topic));
  const method=topics.size>1?"Temporal intersection":topics.size?"Signal query":"Recording statistics";
  $("queryTitle").textContent=queryTitle(q);
  const values=q.conditions.map(c=>conditionSummary(c,state.data.fields)).filter(text=>text!==$("queryTitle").textContent)
    .map(text=>element("span","condition-tag",text));
  if(q.minimum) values.push(element("span","duration-tag",`At least ${q.minimum} s`));
  $("queryPredicates").replaceChildren(...values);
  $("editScope").textContent=scopeName(q)+" ▾";
  $("editScope").setAttribute("aria-label","Change search scope, currently "+scopeName(q));
  $("resultSummary").textContent=`${plural(r.windows.length,"match","matches")} in ${r.matched_recordings} of ${plural(r.searched_recordings,"recording")}`;
  $("queryWorkspace").dataset.hasMatches=String(Boolean(r.windows.length));
  $("recipeStats").textContent=`${method} · ${plural(r.native_calls,"native SDK call")} · ${(r.elapsed_ms/1000).toFixed(2)} s to compute`;
  $("queryRecipe").textContent=r.recipe;
}
async function runSearch(query, dialog) {
  const version=++state.searchVersion, origin=state.mode;
  const result=await readMatches(query);
  if(version!==state.searchVersion||state.mode!==origin)return;
  if(dialog?.open)dialog.close();
  if(state.mode!=="query")await navigate("query",{skipDefault:true});
  if(version!==state.searchVersion)return;
  stopMomentPlayer();
  state.result=result;state.query=structuredClone(query);state.multi=false;state.scopeChanged=false;
  resultSuite="";
  if(!presetFor(query))customQuery=structuredClone(query);
  state.activeKey=result.windows.length?momentKey(result.windows[0]):null;
  $("queryWorkspace").dataset.pane="list";$("showcase").scrollTop=0;
  syncPresetTabs();queryLocation(query);paintQuery();renderFacets();renderList();$("matchList").scrollTop=0;
  if(!phone.matches||!result.windows.length)await showCurrent();
  else $("matchPanel").replaceChildren();
}
function shownWindows() {
  const windows=state.result?.windows||[];
  return resultSuite ? windows.filter(w=>records.get(w.name)?.suite===resultSuite) : windows;
}
function renderFacets() {
  const root=$("suiteFacets"),windows=state.result.windows;
  const counts=new Map();
  for(const w of windows){const suite=records.get(w.name)?.suite;counts.set(suite,(counts.get(suite)||0)+1);}
  const q=state.query;
  const domain=q.group_id?includedItems(q.group_id).map(i=>records.get(i.name)).filter(Boolean):state.data.recordings;
  const suites=suiteOrder.filter(s=>domain.some(r=>r.suite===s&&(!q.suite||r.suite===q.suite)&&(!q.name||r.name===q.name)));
  root.hidden=!windows.length||suites.length<2;root.replaceChildren();
  if(root.hidden)return;
  for(const suite of ["",...suites]){
    const count=suite?(counts.get(suite)||0):windows.length, label=suite?suiteName(suite):"All";
    const filter=button(label,()=>{
      if(resultSuite===suite)return;
      resultSuite=suite;
      const visible=shownWindows();
      if(!visible.some(w=>momentKey(w)===state.activeKey))state.activeKey=momentKey(visible[0]);
      for(const tab of root.children)tab.setAttribute("aria-pressed",String(tab.dataset.suite===suite));
      renderList();$("matchList").scrollTop=0;
      if(!phone.matches)showCurrent();
    });
    filter.dataset.suite=suite;filter.disabled=!count;filter.setAttribute("aria-pressed",String(resultSuite===suite));
    filter.setAttribute("aria-label",`Show ${plural(count,"match","matches")} in ${suite?"LIBERO-"+label:"all suites"}`);
    filter.append(element("span","facet-count",count));root.append(filter);
  }
}
function renderList() {
  const root=$("matchList"), windows=shownWindows();
  const oldScroll=root.scrollTop;root.replaceChildren();
  $("multiMode").hidden=!windows.length;
  $("multiMode").textContent=state.multi?"Done":"Select multiple";
  $("multiMode").setAttribute("aria-pressed",String(state.multi));
  $("bulkTools").hidden=!state.multi||!windows.length;
  $("selectMatches").textContent=`Select all ${windows.length}`;
  if(!windows.length){
    root.append(emptyPanel("No matches",state.result?.emptyScope?"This group has no included clips. Choose another source or restore a clip in Groups.":"Try a wider recording scope or adjust a condition.",button("Edit query",()=>openEditor())));
    return;
  }
  for(const [i,w] of windows.entries()){
    const record=records.get(w.name),key=momentKey(w),row=element("div","match-row");
    row.dataset.key=key;
    if(state.multi){
      const check=element("input");check.type="checkbox";check.dataset.selectKey=key;check.checked=state.selection.has(key);
      check.setAttribute("aria-label",`Select ${record.title}, ${interval(w)}`);
      check.onchange=()=>{try{toggleSelection(w,check.checked);}catch(e){check.checked=state.selection.has(key);showError(e.message);}};
      row.append(check);
    }
    const pick=button("",()=>pickMatch(i),"match-pick");
    pick.setAttribute("aria-label",`Inspect ${record.title}, ${interval(w)}`);
    pick.setAttribute("aria-current",String(key===state.activeKey));
    const photo=element("img","match-thumb");photo.alt="";photo.loading="lazy";if(record.thumbnail)photo.src=record.thumbnail;
    const body=element("span","match-text"),meta=element("span","row-meta");
    meta.append(suiteTag(record.suite),element("time","",interval(w)));
    body.append(meta,element("strong","",titleCase(record.title)));
    const objects=(w.topics||[]).filter(t=>t.includes("/objects/")).map(t=>t.split("/").at(-1).replaceAll("_"," "));
    if(objects.length)body.append(element("small","",objects.join(", ")));
    pick.append(photo,body);row.append(pick);root.append(row);
  }
  root.scrollTop=oldScroll;
}
function pickMatch(index) {
  const win=shownWindows()[index];if(!win)return;
  state.activeKey=momentKey(win);$("queryWorkspace").dataset.pane="detail";
  for(const row of $("matchList").children)row.querySelector(".match-pick")?.setAttribute("aria-current",String(row.dataset.key===state.activeKey));
  if(phone.matches)$("showcase").scrollTop=0;
  return showCurrent();
}
async function showCurrent() {
  const windows=shownWindows(),index=windows.findIndex(w=>momentKey(w)===state.activeKey);
  if(index<0){
    $("matchPanel").replaceChildren();
    return;
  }
  const w=windows[index],record=records.get(w.name),query=state.query;
  await renderEvidence($("matchPanel"),{record,win:w,query,label:`${w.kind==="recording"?"Recording":"Match"} ${index+1} of ${windows.length}`,
    previous:index?()=>pickMatch(index-1):null,next:index+1<windows.length?()=>pickMatch(index+1):null,
    selected:state.selection.has(momentKey(w)),onSelect:()=>{try{toggleSelection(w,!state.selection.has(momentKey(w)));}catch(e){showError(e.message);}},
    onBack:()=>{stopMomentPlayer();$("queryWorkspace").dataset.pane="list";$("showcase").scrollTop=0;
      $("matchList").querySelector('[aria-current="true"]')?.focus({preventScroll:true});},
    onReplay:ts=>replayInterval(record,w,"query",ts),onStreams:()=>openStreams(record,w,query,addSelection)});
}
phone.addEventListener("change",e=>{
  if(state.mode!=="query")return;
  if(e.matches && $("queryWorkspace").dataset.pane==="list")stopMomentPlayer();
  if(!e.matches && state.result && !$("matchPanel").childElementCount)showCurrent();
});

function renderSelection() {
  const n=state.selection.size;
  $("selectionBar").hidden=!n||state.mode==="policy";
  $("barCount").textContent=`${plural(n,"moment")} selected`;
  for(const el of document.querySelectorAll("[data-select-key]")){
    const checked=state.selection.has(el.dataset.selectKey);
    if(el.type==="checkbox")el.checked=checked;
    else{el.setAttribute("aria-pressed",String(checked));el.textContent=checked?"Selected ✓":"+ Select moment";}
  }
}
function toggleSelection(w,checked,update=true) {
  const key=momentKey(w);
  if(checked){
    if(!state.selection.has(key)){
      if(state.selection.size>=100)throw Error("A selection holds 100 moments. Save this group or remove a moment first.");
      state.selection.set(key,{...w,query:"query" in w?w.query:structuredClone(state.query)});
    }
  }else state.selection.delete(key);
  if(update){persistSelection();renderSelection();}
}
function addSelection(w){toggleSelection(w,true);}
$("multiMode").onclick=()=>{state.multi=!state.multi;renderList();};
$("selectMatches").onclick=()=>{
  try{
    const ws=shownWindows();
    if(new Set([...state.selection.keys(),...ws.map(momentKey)]).size>100)throw Error("Select up to 100 moments at a time. Narrow the query or choose individual matches.");
    ws.forEach(w=>toggleSelection(w,true,false));persistSelection();renderSelection();
  }catch(e){showError(e.message);}
};

function buildPresetTabs() {
  const root=$("queryPresets");
  root.replaceChildren();
  for(const preset of [...state.data.presets,{id:"custom",label:"Custom query"}]){
    const tab=button(preset.label,async()=>{
      if(tab.getAttribute("aria-selected")==="true"&&!state.scopeChanged){
        state.searchVersion++;
        return;
      }
      const scope=state.query||initialQuery();
      const q=preset.id==="custom" ? {...structuredClone(customQuery),suite:scope.suite,name:scope.name,group_id:scope.group_id} : configFor(preset,scope);
      showError();
      try{await runSearch(q);}
      catch(e){showError(e.message);}
    });
    tab.id="preset-"+preset.id;tab.dataset.preset=preset.id;tab.title=preset.title||"Return to your edited query";
    tab.setAttribute("role","tab");tab.setAttribute("aria-controls","appliedQuery");
    root.append(tab);
  }
  syncPresetTabs();
}
function syncPresetTabs() {
  const id=state.query?(presetFor(state.query)?.id||"custom"):"";
  for(const [i,tab] of [...$("queryPresets").children].entries()){
    const active=tab.dataset.preset===id;
    tab.hidden=tab.dataset.preset==="custom"&&!customQuery;
    tab.setAttribute("aria-selected",String(active));tab.tabIndex=active||(!id&&!i)?0:-1;
    if(active)$("appliedQuery").setAttribute("aria-labelledby",tab.id);
  }
}
$("queryPresets").onkeydown=event=>{
  const tabs=[...event.currentTarget.children].filter(tab=>!tab.hidden);
  const i=tabs.indexOf(event.target);
  if(i<0)return;
  const next={ArrowRight:(i+1)%tabs.length,ArrowLeft:(i+tabs.length-1)%tabs.length,Home:0,End:tabs.length-1}[event.key];
  if(next===undefined)return;
  event.preventDefault();
  tabs.forEach((tab,index)=>tab.tabIndex=index===next?0:-1);
  tabs[next].focus();
};
function includedItems(groupId) {
  const group=saved.groups.find(g=>g.id===groupId);
  return membersOf(saved,group).filter(i=>group.reviews?.[i.id]!=="exclude");
}
function fillScope(keepSuite,keepTask) {
  const groupId=$("labGroup").value;
  const names=groupId?new Set(includedItems(groupId).map(i=>i.name)):null;
  const available=state.data.recordings.filter(r=>!names||names.has(r.name));
  const suites=suiteOrder.filter(s=>available.some(r=>r.suite===s));
  $("labSuite").replaceChildren(new Option("All suites",""),...suites.map(s=>new Option(`LIBERO-${suiteName(s)}`,s)));
  $("labSuite").value=suites.includes(keepSuite)?keepSuite:"";
  const tasks=available.filter(r=>!$("labSuite").value||r.suite===$("labSuite").value);
  $("labTask").replaceChildren(new Option("All tasks",""),...tasks.map(r=>new Option(titleCase(r.title),r.name)));
  $("labTask").value=tasks.some(r=>r.name===keepTask)?keepTask:"";
  scopeSummary();
}
function scopeSummary(){
  $("scopeSummary").textContent="Search in "+scopeName({group_id:$("labGroup").value,suite:$("labSuite").value,name:$("labTask").value});
}
function openEditor(groupId,focusScope=false) {
  editor=structuredClone(state.query || configFor(state.data.presets.find(p=>p.id==="raised_open")));
  if(groupId){editor.group_id=groupId;editor.suite="";editor.name="";}
  const groups=saved.groups.filter(g=>!g.archived&&includedItems(g.id).length);
  $("labGroup").replaceChildren(new Option("LIBERO archive",""),...groups.map(g=>new Option(g.title,g.id)));
  $("labGroup").value=groups.some(g=>g.id===editor.group_id)?editor.group_id:"";
  fillScope(editor.suite,editor.name);
  $("minimumDuration").value=editor.minimum;$("clusterGap").value=editor.gap;
  $("scopeSettings").open=Boolean(groupId||focusScope);
  $("editorError").textContent="";$("openRecipe").hidden=!state.result?.recipe||Boolean(groupId);
  renderEditorConditions();openDialog("editorDialog");
  if(focusScope)$("labGroup").focus();
}
function selectControl(label,values,selected,onChange) {
  const select=element("select");
  select.setAttribute("aria-label",label);select.replaceChildren(...values.map(([value,text])=>new Option(text,value)));
  select.value=String(selected);select.onchange=()=>onChange(select.value);
  return select;
}
function renderEditorConditions() {
  const root=$("conditions");root.replaceChildren();
  editor.conditions.forEach((c,i)=>{
    const f=state.data.fields.find(f=>f.id===c.field),row=element("div","condition-editor"),line=element("div","condition-line");
    const field=selectControl(`Signal ${i+1}`,state.data.fields.map(f=>[f.id,f.label]),c.field,id=>{
      const next=state.data.fields.find(f=>f.id===id);
      editor.conditions[i]={field:id,op:next.kind==="boolean"?"eq":"gt",value:next.kind==="boolean"?true:0};
      renderEditorConditions();
    });
    const remove=button("×",()=>{editor.conditions.splice(i,1);renderEditorConditions();},"close-button");
    remove.setAttribute("aria-label",`Remove condition ${i+1}`);remove.disabled=editor.conditions.length===1;
    line.append(field,remove);row.append(line);
    const values=element("div","condition-values");
    const aggs=[["","At each sample"]];
    if(f.kind!=="boolean"&&!/\.\d/.test(f.path))aggs.push(["min","Recording minimum"],["max","Recording maximum"],["mean","Recording mean"],["rate","Sample rate"],["count","Sample count"]);
    if(aggs.length>1)values.append(selectControl(`Measure ${i+1}`,aggs,c.aggregate||"",value=>{if(value)c.aggregate=value;else delete c.aggregate;}));
    else values.classList.add("two-values");
    const ops=f.kind==="boolean"?["eq"]:["gt","geq","lt","leq","eq","neq"];
    const words={eq:"equals",neq:"differs from",lt:"below",leq:"at most",gt:"above",geq:"at least"};
    if(ops.length>1)values.append(selectControl(`Comparison ${i+1}`,ops.map(op=>[op,words[op]]),c.op,op=>{c.op=op;}));
    else values.append(element("span","field-help","is"));
    if(f.kind==="boolean")values.append(selectControl(`Value ${i+1}`,[["true","True"],["false","False"]],c.value,v=>{c.value=v==="true";}));
    else{const input=element("input");input.type="number";input.step="any";input.required=true;input.value=c.value;input.setAttribute("aria-label",`Value ${i+1}`);input.oninput=()=>{c.value=input.valueAsNumber;};values.append(input);}
    row.append(values);
    if(f.units && f.units!=="boolean")row.append(element("small","field-help",f.units));
    root.append(row);
  });
  $("addCondition").disabled=editor.conditions.length>=6;
}
$("editQuery").onclick=()=>openEditor();$("editScope").onclick=()=>openEditor(null,true);
$("labGroup").onchange=()=>fillScope("","");$("labSuite").onchange=()=>fillScope($("labSuite").value,"");
$("labTask").onchange=scopeSummary;
$("addCondition").onclick=()=>{editor.conditions.push({field:"gripper",op:"lt",value:0});renderEditorConditions();};
$("editorForm").onsubmit=async e=>{
  e.preventDefault();
  Object.assign(editor,{group_id:$("labGroup").value,suite:$("labSuite").value,name:$("labTask").value,minimum:$("minimumDuration").valueAsNumber,gap:$("clusterGap").valueAsNumber});
  try{await runSearch(editor,$("editorDialog"));}catch(err){$("editorError").textContent=err.message;}
};
$("openRecipe").onclick=()=>openDialog("recipeDialog");
$("downloadRecipe").onclick=()=>download("mosaico-query.py",state.result.recipe,"text/x-python");

function saveDraftSettings() {
  draftSettings={destination:$("groupDestination").value,title:$("groupName").value,notes:$("groupNotes").value,context:$("groupContext").value,cameras:$("groupCameras").checked};
  persistSelection();
}
function destinationMode() {
  const create=!$("groupDestination").value;
  $("newGroupFields").hidden=!create;$("groupName").required=create;
  $("notesField").hidden=!create;
  $("saveGroup").textContent=create?"Create group":"Add to group";
}
function drawSelection() {
  const root=$("selectedItems");root.replaceChildren();
  const ws=[...state.selection.values()];
  $("selectionSummary").textContent=`${plural(ws.length,"moment")} from ${plural(new Set(ws.map(w=>w.name)).size,"recording")}`;
  for(const w of ws){
    const r=records.get(w.name),row=element("div","selection-item"),copy=element("div");
    copy.append(element("strong","",titleCase(r.title)),element("small","",`${interval(w)} · ${queryTitle(w.query)}`));
    const remove=button("Remove",()=>{toggleSelection(w,false);if(state.selection.size)drawSelection();else $("selectionDialog").close();},"text-button");
    row.append(copy,remove);root.append(row);
  }
}
$("openSelection").onclick=()=>{
  if(!state.selection.size)return;
  const groups=saved.groups.filter(g=>!g.archived);
  $("groupDestination").replaceChildren(new Option("Create a new group",""),...groups.map(g=>new Option(g.title,g.id)));
  $("groupDestination").value=groups.some(g=>g.id===draftSettings.destination)?draftSettings.destination:"";
  $("groupName").value=draftSettings.title||"";$("groupNotes").value=draftSettings.notes||"";
  $("groupContext").value=draftSettings.context??"0";$("groupCameras").checked=Boolean(draftSettings.cameras);
  $("selectionError").textContent="";drawSelection();destinationMode();openDialog("selectionDialog");
};
$("groupDestination").onchange=()=>{destinationMode();saveDraftSettings();};
$("selectionForm").addEventListener("input",saveDraftSettings);
$("selectionForm").onsubmit=async e=>{
  e.preventDefault();const destination=$("groupDestination").value;
  const title=$("groupName").value.trim();
  if(!destination&&!title){$("selectionError").textContent="Enter a name for this group.";return;}
  $("saveGroup").disabled=true;
  try{
    const response=await mutateGroup({operation:destination?"add":"create",id:destination,title,description:$("groupNotes").value,
      windows:[...state.selection.values()],context_s:$("groupContext").valueAsNumber,include_cameras:$("groupCameras").checked},"Verifying and saving the selected clips…");
    state.selection.clear();draftSettings={};persistSelection();renderSelection();$("selectionDialog").close();
    groupDesk.active=response.group_id;groupDesk.filter="auto";groupDesk.queue=null;groupDesk.message="";
    await navigate("groups",{storeCurrent:true});
  }catch(err){$("selectionError").textContent=err.message;}
  finally{$("saveGroup").disabled=false;}
};

async function replayInterval(record,win,origin,sample) {
  try{
    await navigate("replay",{replayReady:true});
    state.replayOrigin=origin;state.replayName=record.name;
    $("returnWorkspace").textContent=origin==="groups"?"‹ Back to group":"‹ Back to match";
    $("replayOrigin").textContent=interval(win);
    $("replayKeep").hidden=$("replayExclude").hidden=true;
    $("replayReturn").hidden=false;
    populate(record.suite,record.task,record.name);
    if(displayedName!==record.name||!episode||$("error").textContent)await openRecording();
    if(state.mode!=="replay"||displayedName!==record.name||!episode||$("error").textContent)return;
    const a=BigInt(sample||win.start_ns), b=sample? a+BigInt(Math.round(1e9/record.fps)):BigInt(win.end_ns);
    const start=episode.rows.findIndex(row=>BigInt(row[0])>=a);
    const next=episode.rows.findIndex(row=>BigInt(row[0])>=b);
    const end=(next<0?episode.rows.length:next)-1;
    if(start>=0&&end>=start){
      let index=intervals.findIndex(w=>w.start===start&&w.end===end);
      if(index<0){index=intervals.length;intervals.push({start,end});}
      chooseInterval(index);
      $("replayKeep").hidden=$("replayExclude").hidden=origin!=="groups"||!groupDesk.queue;
    }
  }catch(e){$("replayOrigin").textContent=e.message;}
}
$("returnWorkspace").onclick=()=>navigate(state.replayOrigin||"query");
$("replayKeep").onclick=()=>groupDesk.decide("keep",true);$("replayExclude").onclick=()=>groupDesk.decide("exclude",true);
$("findForGroup").onclick=()=>navigate("query");
document.querySelectorAll(".studio-nav [data-workspace]").forEach(b=>b.onclick=()=>navigate(b.dataset.workspace));
document.querySelector(".studio-nav").inert=false;
document.addEventListener("libero-recording-opened",event=>{
  if(!$("replayReturn").hidden && event.detail!==state.replayName){
    $("replayKeep").hidden=$("replayExclude").hidden=true;
    $("replayOrigin").textContent="";
  }
});
navigate(document.body.dataset.workspace);
