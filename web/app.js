import {dialog, show, close, toast, ico, esc, avatar, profiles, teamForm, suggested, connect, chosen, saveTeam, resumeTeam, api, setup} from "./team.js"
import {interview,requestsCustomApp} from "./brief.js"
import {isLegacy} from "./roster.js"
import {library} from "./skills.js"
const $=s=>document.querySelector(s)
const shell=$("#shell"), prompt=$("#prompt"), list=$("#messages")
const modes={
  auto:["MATE picks","sparkles","Describe your goal. See the suggested result as you type, and change it anytime."],
  ask:["Answer","message-square","Discuss a problem, compare ideas, or plan a project."],
  build:["Website","panels-top-left","A responsive page you can preview, test and download."],
  app:["Full-stack app","database","Choose a built-in records app or a custom Python and SQLite app written from scratch."],
  code:["Code project","code-xml","Download source for a different framework, language or multi-file project."]
}
const formatName=format=>format==="custom"?"Custom full-stack app":modes[format][0]
const hasPreview=format=>format==="app"||format==="build"
const examples={
  ask:"Compare three ways to solve this problem and recommend one based on the tradeoffs. The problem is ",
  build:"Design a responsive website for ",
  app:"Build a full-stack app with SQLite that helps me ",
  code:"Create a working code project with tests and setup instructions for "
}
const drafts=new Map()
const briefs=new Map()
const latestProject=()=>[...turns].reverse().find(t=>t.files.length)
let revision=null
let mode="auto", chat=null, turns=[], history=[], timer, seq=0, active=false, submission, loaded=false
let roster=[], budget=6, native=false
let savedTeam=null,teamRevision=0
const current=()=>turns.at(-1)
const running=x=>["running","queued"].includes(x?.state)
const displayName=m=>profiles.find(p=>p.id===m.provider)?.label||m.provider
function recommendOutput(text){
  if(/^(what|how|why|can you explain|explain|compare|plan|brainstorm|review|summari[sz]e)\b/i.test(text))return "ask"
  if(/\b(php|laravel|django|flask|fastapi|express(?:\.js|js)|node\.?js|next\.?js|react|vue\.?js|svelte|angular|spring boot|ruby on rails|asp\.net|mysql|postgres(?:ql)?|mongodb|authentication|stripe|oauth|multi[- ]tenant)\b/i.test(text))return "code"
  if(requestsCustomApp(text)&&(/\b(full[ -]?stack|app|dashboard|tracker|crm|inventory)\b/i.test(text)||
    (/\b(front[ -]?end|website|web page)\b/i.test(text)&&/\b(back[ -]?end|database|sqlite|api)\b/i.test(text))))return "app"
  if(/\b(custom backend|api server)\b/i.test(text))return "code"
  if(/\b(full[ -]?stack|sqlite|database|backend|web app|dashboard|tracker|crm|crud|watchlist|inventory|keep track|track my|manage my)\b/i.test(text))return "app"
  if(/\b(website|web site|landing page|portfolio|webpage|web page|html|calculator)\b/i.test(text))return "build"
  if(/\b(create|write|develop|build|code|make|generate)\b/i.test(text)&&/\b(script|python|typescript|repo|codebase|project|module|extension|library|package|cli)\b/i.test(text))return "code"
  if(/\bapp\b/i.test(text))return "app"
  return "ask"
}
function infer(text){
  if(latestProject())return revision?latestProject().request.mode:"ask"
  return mode==="auto"?recommendOutput(text):mode
}
document.querySelectorAll("[data-i]").forEach(node=>node.outerHTML=ico(node.dataset.i))
function safeAsync(fn){
  return (...args)=>Promise.resolve().then(()=>fn(...args)).catch(e=>toast(e.message))
}
const time=t=>new Date(t*1000).toLocaleTimeString([],{hour:"numeric",minute:"2-digit"})
const userTitle=t=>t.replace(/\s+/g," ").trim()
function sync(){
  roster=savedTeam?.members??suggested()
  budget=savedTeam?.limit??6
  $("#linked").textContent=profiles.filter(p=>!isLegacy(p.id)&&p.usable&&["Verified","Local","Signed in","Models available"].includes(p.state)).length+" ready"
  $("#roster").innerHTML='<span class="avatars">'+roster.slice(0,4).map(m=>avatar(m.provider)).join("")+'</span>'+(roster.length>1?roster.length+" models":"My team")+ico("chevron-down")
  $("#choose").innerHTML=ico("users-round")+esc(roster.length>1?"Team of "+roster.length:roster[0]?displayName(roster[0]):"Choose model")+ico("chevron-down")
  updatePick()
  if(latestProject())$("#mode").innerHTML=revision?"Cancel revision":ico("message-square")+"Discuss"
  const coordinated=roster[0]?.provider==="codex"
  const calls=coordinated?roster.length+1:budget
  $("#budget").textContent=active?current().used+" / "+current().budget+" calls":(coordinated?"":"Up to ")+calls+(calls===1?" AI call":" AI calls")
  $("#budget").title=coordinated?"One plan, "+(roster.length-1)+" specialist contributions and one review.":"The maximum number of times MATE can ask an AI for work on this request."
  $("#send").innerHTML=ico(active?"circle-stop":"arrow-up")
  $("#send").title=active?"Stop request":"Review and send"
  $("#send").setAttribute("aria-label",$("#send").title)
  const paused=current()?.state==="paused"
  $("#send").disabled=!loaded||paused
  $("#notice").textContent=paused?"Continue or stop the paused request to send another message here.":active?"Your team is working. You can leave this chat and come back.":latestProject()?
    (revision?"Revision requested. A new version will be created after approval.":"Discussion only. Choose Request changes to create another version."):""
}
async function setTeam(value){
  ++teamRevision
  const selection=await saveTeam(value)
  ++teamRevision
  savedTeam=selection
  native=false
  sync()
}
async function restoreTeam(){
  const revision=++teamRevision
  const selection=await chosen()
  if(revision===teamRevision&&!dialog.open){
    savedTeam=selection
    sync()
  }
}
window.addEventListener("focus",safeAsync(async()=>{
  if(loaded&&!dialog.open&&!shell.classList.contains("locked"))await restoreTeam()
}))
window.addEventListener("resize",()=>{if(prompt.value)size()})
function plan(request=false,brief=null,chosenFormat=null){
  const text=prompt.value.trim()
  if(request&&!text){prompt.focus();return}
  const format=chosenFormat||infer(text),reviewedChat=chat
  const version=revision
  if(request&&format!=="ask"&&brief===null){
    if(version&&latestProject()?.id!==version){revision=null;sync();toast("The latest version changed. Request changes again.");return}
    const key=chat||"new",saved=briefs.get(key)
    const previous=saved?.text===text?saved:null
    const custom=["app","custom"].includes(previous?.format)?previous.format==="custom":requestsCustomApp(text)
    interview(format,previous?.answers||{},!!version,custom,(answers,selected)=>{
      if(chat!==reviewedChat||version!==revision||(version&&latestProject()?.id!==version)){
        revision=null;close();sync();toast("The chat or project version changed. Review your message again.")
        return
      }
      briefs.set(key,{text,answers,format:selected})
      plan(true,answers,selected)
    })
    return
  }
  teamForm({members:structuredClone(roster),limit:budget,native,mode:format,modeName:formatName(format),
    text:request?text:"",brief:brief||{},hasContext:turns.some(t=>t.state==="done"),
    save:async (value,defaultLimit=value.limit)=>{
      if(!request){await setTeam(value);close();toast("Team saved on this PC.");return}
      if(chat!==reviewedChat)throw Error("The original chat was deleted. Edit your message and review it again.")
      if(version&&latestProject()?.id!==version)throw Error("The version changed. Request changes again.")
      const data={...value,prompt:text,mode:format,chat,brief:brief||{},revise_from:version}
      const key=JSON.stringify(data)
      if(submission?.key!==key)submission={key,id:crypto.randomUUID()}
      const result=await api("/runs","POST",{...data,id:submission.id})
      let saveFailed=false
      try{await setTeam({...value,limit:defaultLimit})}catch{
        savedTeam={members:value.members,limit:defaultLimit}
        saveFailed=true
      }
      native=false
      submission=null;prompt.value="";size()
      close()
      drafts.delete(chat||"new")
      briefs.delete(chat||"new")
      await openChat(result.chat,true)
      if(saveFailed)toast("Request started. Your team could not be saved for the next launch.")
    }})
}
function size(){
  prompt.style.height="auto"
  prompt.style.height=Math.min(prompt.scrollHeight+3,190)+"px"
}
function updatePick(){
  if(latestProject())return
  const text=prompt.value.trim()
  const choice=mode==="auto"&&text?infer(text):mode
  const label=mode==="auto"&&text?"Auto · "+modes[choice][0]:modes[mode][0]
  $("#mode").innerHTML=ico(modes[mode][1])+esc(label)+ico("chevron-down")
  $("#mode").title="Choose what MATE should deliver"
}
prompt.oninput=()=>{size();drafts.set(chat||"new",prompt.value);updatePick()}
prompt.onkeydown=e=>{
  if(e.key==="Enter"&&!e.isComposing&&!e.shiftKey){e.preventDefault();$("#composer").requestSubmit()}
}
$("#composer").onsubmit=e=>{
  e.preventDefault()
  if(!loaded||current()?.state==="paused")return
  if(active){safeAsync(async()=>{await api("/runs/"+current().id+"/stop","POST",{});await poll()})();return}
  plan(true)
}
function chatRow(h,body){
  const name=esc(userTitle(h.title))
  const remove=running(h)?"":'<button type="button" class="icon remove-chat" data-remove="'+h.chat+'" title="Delete chat" aria-label="Delete chat '+name+'">'+ico("trash-2")+'</button>'
  return '<div class="chat-row">'+body+remove+'</div>'
}
function confirmDelete(id){
  const entry=history.find(x=>x.chat===id)
  if(!entry||running(entry))return
  show("Delete chat?",'<p class="delete-title">'+esc(userTitle(entry.title))+'</p><p class="fine">This permanently deletes the conversation and all its saved project versions in MATE. Downloaded files stay on your computer.</p>',
    '<button data-do="cancel">Cancel</button><button class="danger" data-do="erase" data-target="'+entry.chat+'">Delete chat</button>')
  dialog.querySelector('[data-do="cancel"]').focus()
}
async function eraseChat(button){
  const id=button.dataset.target
  button.disabled=true
  try{
    await api("/chats/"+id,"DELETE",{})
    drafts.delete(id)
    briefs.delete(id)
    if(button.isConnected)close()
    if(id===chat)await openChat(null)
    else await poll()
    toast("Chat deleted.")
  }finally{button.disabled=false}
}
let recentMarkup
function renderHistory(){
  const recent=history.length?history.map(h=>chatRow(h,'<button data-chat="'+h.chat+'" title="'+esc(h.title)+'" class="'+(chat===h.chat?"current":"")+'">'+(running(h)?"◌  ":"")+esc(userTitle(h.title))+'</button>')).join(""):"<p>Your conversations will appear here.</p>"
  const target=$("#recent")
  if(recentMarkup!==recent){target.innerHTML=recent;recentMarkup=recent}
  const title=history.find(x=>x.chat===chat)?.title
  $("#title").textContent=title||"New chat"
  document.title=title?title.slice(0,38)+" · MATE":"MATE"
  $("#delete").hidden=!chat||active
}
function prose(raw){
  return raw.split("```").map((part,i)=>{
    if(i%2)return "<pre>"+esc(part.replace(/^[a-zA-Z+0-9._-]*\n/,""))+"</pre>"
    return part.trim().split(/\n\n+/).map(s=>"<p>"+esc(s).replace(/^#{1,4} (.+)$/gm,"<strong>$1</strong>").replace(/\*\*([^*\n]+)\*\*/g,"<strong>$1</strong>").replace(/`([^`\n]+)`/g,"<code>$1</code>")+"</p>").join("")
  }).join("")
}
function controls(t){
  const preview=hasPreview(t.request.mode)
  return '<div class="bundle">'+ico("folder-open")+'<div><b>'+formatName(t.request.mode)+'</b><small>'+t.files.length+' source file'+(t.files.length===1?"":"s")+(t.request.mode==="app"?" + SQLite server":"")+'</small></div><button class="secondary" data-view="'+t.id+'">'+ico(preview?"eye":"files")+(preview?"Preview":"View files")+'</button><a class="btn primary" href="/api/runs/'+t.id+'/download" download>'+ico("download")+'Download</a></div>'
}
function verificationReport(v,label,mode){
  const state=["PASSED","FAILED","UNVERIFIED"].includes(v?.status)?v.status:"UNVERIFIED"
  const names={files:"Files",source:"Source",browser:"Browser",backend:"Backend",sql:"SQL",runtime:"Execution"}
  const details=Object.entries(v?.checks||{}).map(([key,value])=>esc(names[key]||key)+" · "+esc(value))
  const reasons=v?.reasons||["No complete verification was recorded."]
  return '<section class="verification" aria-label="'+esc(label)+'"><strong'+(state==="FAILED"?' class="danger"':"")+'>'+esc(label)+' · '+state+'</strong>'+
    (details.length?'<div><small>'+details.join(" &nbsp; / &nbsp; ")+'</small></div>':"")+
    reasons.map(text=>'<div>'+esc(text)+'</div>').join("")+
    (mode==="build"?'<div class="visual-review">This verdict covers the listed checks only. Compare the layout and visual style with your brief.</div>':"")+
    (v?.checks?.sql==="UNVERIFIED"?'<div>Start Docker Desktop in Linux container mode. Check the pinned Python image in the README, then select Test in Docker.</div>':"")+'</section>'
}
function browserReport(b,key,expanded=false,overall){
  if(!b)return ""
  const status=["passed","failed","partial","unavailable"].includes(b.status)?b.status:"unavailable"
  const onlySteps=status==="passed"&&overall!=="PASSED"
  const headline=onlySteps?"Browser observations":{passed:"Browser checks passed",failed:"Browser checks found issues",partial:"Some browser checks ran",unavailable:"Browser checks unavailable"}[status]
  const checks=Array.isArray(b.checks)?b.checks:[], issues=Array.isArray(b.issues)?b.issues:[]
  const results=items=>items.map(item=>'<li>'+esc(item)+'</li>').join("")
  return '<details class="browser-report '+(onlySteps?"observations":status)+'" data-run="'+esc(key)+'" '+(expanded?"open":"")+'><summary>'+headline+
    (checks.length?" · "+checks.length+(checks.length===1?" step":" steps"):"")+'</summary>'+
    (issues.length?'<ul class="issues">'+results(issues)+'</ul>':"")+
    (checks.length?'<ul>'+results(checks)+'</ul>':"")+
    '<small>Checks use a separate browser and temporary data. Only the steps shown here were tested.</small></details>'
}
function managerOutcome(t){
  if(!t.request.protect_credits||!t.steps?.length)return ""
  const team=t.request.members,ids=new Set()
  let online=0,local=0,failed=0
  for(const s of t.steps){
    const m=team[s.member]
    if(!m)continue
    if(m.provider==="ollama")local++
    else online++
    if(s.state==="done")ids.add(m.provider+"/"+m.model)
    if(["failed","interrupted"].includes(s.state))failed++
  }
  const submitted=online+local
  const failures=failed?" · "+failed+" failed "+(failed===1?"attempt":"attempts"):""
  return '<div class="manager-outcome"><div><b>'+ids.size+' of '+team.length+' models contributed</b><span>'+online+' online · '+local+' local'+failures+'</span></div><small>'+submitted+' requests sent'+(Number.isInteger(t.budget)?" of "+t.budget+" approved":"")+'. Each model counts once when its work is accepted. Provider charges may differ.</small></div>'
}
function reviewedAnswer(t,open){
  const r=t.review
  const verdict=t.files?.length?verificationReport(t.verification,"Original build",t.request.mode):""
  if(!r)return prose(t.answer)+verdict
  const browser=browserReport(r.browser,t.id+"-browser",open.has(t.id+"-browser"),t.verification?.status)
  if(!r.scores)return prose(r.answer||t.answer)+verdict+'<section class="review">'+browser+
    (t.files?.length?'<a class="btn secondary" data-report href="/api/runs/'+esc(t.id)+'/report" download>'+ico("download")+'Download build report</a>':"")+'</section>'
  function section(id,title,content){
    const key=t.id+"-"+id
    return '<details data-run="'+key+'" '+(open.has(key)?"open":"")+'><summary>'+esc(title)+'</summary>'+content+'</details>'
  }
  const scores=r.scores.map(g=>'<div class="grade"><b>'+esc(g.criterion)+'</b><strong>'+esc(g.score)+'/100</strong><p>'+esc(g.evidence)+'</p></div>').join("")
  const tasks=r.tasks.map(task=>{
    const author=task.owns.length===1?r.file_actors?.[task.owns[0]]:null
    const model=t.request.members[Number.isInteger(author)?author:r.actors?.[task.slot]??task.slot]
    const part=task.owns.join(", ")||(t.request.mode==="ask"?"Answer section":"Advisory review")
    return '<div class="assignment"><b>'+esc(displayName(model))+' · '+esc(model.model)+'</b><small>'+esc(part)+'</small><p>'+esc(task.reason)+'</p><p>'+esc(task.prompt)+'</p></div>'
  }).join("")
  const advice=r.suggestions.map(s=>'<li>'+esc(s)+'</li>').join("")
  const opinions=Object.entries(r.advisory_notes||{}).map(([slot,note])=>{
    const model=t.request.members[r.actors?.[slot]??slot]
    const role=t.request.mode==="custom"?(slot==="5"?"Functionality advisor":"Design advisor"):""
    const limited=r.advisor_excerpts?.[slot]||[]
    return '<div class="assignment"><b>'+esc(displayName(model))+' · '+esc(model.model)+'</b>'+
      (role?'<small>'+role+'</small>':"")+'<p>'+esc(note)+'</p>'+
      (limited.length?'<small>Partial or omitted files · '+esc(limited.join(", "))+'</small>':"")+'</div>'
  }).join("")
  const boundaries=Object.entries(r.interfaces||{}).map(([key,text])=>
    '<div class="assignment"><b>'+esc(({storage:"Database fields",http:"API requests and responses",dom:"Interface controls",static_ids:"Required page elements"})[key]||key)+'</b><p>'+esc(Array.isArray(text)?text.join(", "):text)+'</p></div>').join("")
  const reviewer=t.request.local_review?"Local":r.actors?.[0]?esc(t.request.members[r.actors[0]].model):"Codex"
  const answer=t.request.local_review&&t.verification?.status!=="PASSED"?r.answer?.replace(/^MATE verified the app locally\. /,""):r.answer
  return (answer?prose(answer):"")+verdict+'<section class="review" aria-label="'+reviewer+' review">'+
    (t.request.local_review?'<div class="review-heading"><div><strong>Local review</strong><small>Automatic checks and two independent advisors</small></div></div>':
    '<div class="review-heading"><div><strong>'+reviewer+' review</strong><small>Advisory score · '+r.scores.length+' equally weighted criteria</small></div><b>'+esc(r.overall)+'<small>/100</small></b></div>')+
    managerOutcome(t)+(r.warnings||[]).map(w=>'<p class="danger">'+esc(w)+'</p>').join("")+
    browser+
    (scores?section("criteria","Scores and evidence",scores):"")+
    (opinions?section("advisors","Advisor notes",opinions):"")+
    (advice?section("ideas","Suggested changes · none applied",'<ul>'+advice+'</ul>'):"")+
    section("tasks","Assignments and prompts",tasks)+
    (boundaries?section("handoffs","Shared build plan",boundaries):"")+
    section("checks","Verification details",'<p>'+esc(r.checks?.length?"Recorded source checks · "+r.checks.join(", "):"No source checks were recorded.")+'</p>'+
      (r.limited?'<p>Some earlier source was provided as excerpts.</p>':"")+
      (t.files?.length?'<a class="btn secondary" data-report href="/api/runs/'+esc(t.id)+'/report" download>'+ico("download")+'Download build report</a>':"")+
      '<p>Draft SHA-256<br><code>'+esc(r.digest)+'</code></p>')+
    '<small>'+(t.request.mode==="custom"?(r.browser?.isolated?"MATE started this server in an offline container. ":"Server execution was not verified. ")+"Review the files before running python server.py from the extracted folder. ":r.components?"Your team chose the fields, design, wording and actions. MATE supplied the interface components and Python/SQLite service. ":"")+
      (r.checks?.length&&!r.browser?"No browser test was recorded. ":"")+'Suggestions require a separate request.</small></section>'
}
function elapsed(start,end=Date.now()/1000){
  const seconds=Math.max(0,Math.floor(end-start))
  return seconds<60?seconds+"s":Math.floor(seconds/60)+"m "+seconds%60+"s"
}
function buildProgress(t){
  const working=t.steps.filter(s=>s.state==="running")
  if(!working.length)return t.request.isolated_test?"Checking the app":t.steps.length===5?"Checking the page offline":t.steps.length?"Checking the files":"Preparing the team"
  if(working.length===1&&working[0].title.includes(" · backup"))return "Finishing "+working[0].title.split(" · ")[0]+" with a local backup"
  if(working.length>1&&working.every(s=>s.member>=5))return "Reviewing the app"
  if(working.length>1)return "Building the app"
  const slot=working[0].member
  if(!slot)return t.steps.length===1?"Planning the build":"Scoring the finished files"
  return ["","Writing the backend","Designing the page","Connecting the controls",
    "Defining the database","Checking data flow","Reviewing usability"][slot]||"Working"
}
function recovery(t){
  if(!t.error)return ""
  if(t.batch_repair){
    const batch=t.batch_repair
    return '<section class="review" aria-label="Repair approval"><strong>Public checks failed</strong>'+
      (batch.spent?'<p>A repair was already reserved. MATE will not send it again.</p>':
        '<p>Send the listed failures and source excerpts to Codex ('+esc(batch.model)+' · '+esc(batch.effort||"default")+' effort) for one patch? This uses 1 of '+esc(t.budget-t.used)+' remaining requests and may use paid credits. MATE will verify the model before reserving a request and recheck edits locally.</p>'+
        '<p>Files shared · '+batch.paths.map(esc).join(", ")+'</p>'+
        '<details data-run="'+esc(t.id)+'-repair"><summary>Review the exact message</summary><pre>'+esc(batch.prompt)+'</pre></details>'+
        '<p role="status" hidden></p><p role="alert" class="danger" hidden></p>'+
        '<button class="primary" data-repair="'+t.id+'">Approve one Codex repair</button>')+
      '<button data-keep="'+t.id+'">Keep original draft</button></section>'
  }
  if(t.saved_steps==null)return '<p class="danger">'+esc(t.error)+'</p>'+(t.state==="failed"&&t.steps.some(s=>s.state==="done")?'<p class="fine">There are no saved replies to continue from. Nothing was sent again.</p>':"")
  const when=t.resume_at?" MATE will continue automatically after "+new Date(t.resume_at*1000).toLocaleString()+" while open.":""
  const label=t.retry_online?"Approve one more Codex attempt"+(t.extra?" (+"+t.extra+" to budget)":""):t.extra?"Approve "+t.extra+" more "+(t.extra===1?"call":"calls")+" and continue":"Continue"
  return '<section class="review" role="status"><strong>Paused · '+t.saved_steps+' completed '+(t.saved_steps===1?"step":"steps")+' saved</strong><p>'+esc(t.error+when)+'</p>'+
    (t.verification?verificationReport(t.verification,"Saved work",t.request.mode):"")+
    (t.repair_files?.length?'<p>A saved draft failed Python checks. Continuing authorizes a replacement for <b>'+esc(t.repair_files.join(", "))+'</b>. Other valid files stay saved.</p>':'')+
    (t.file_count?'<p>MATE has split the larger assignments into '+t.file_count+' files. Each file is saved separately. The final review is included in the total.</p>':'')+
    (t.can_resume?'<button class="primary" data-resume="'+t.id+'">'+esc(label)+'</button>':'<p>This plan needs '+(t.budget+t.extra)+' requests. The maximum is 18.</p>')+
    '<button data-stop="'+t.id+'">Stop request</button></section>'
}
function renderTurns(){
  const open=new Set([...list.querySelectorAll("details[open]")].map(x=>x.dataset.run))
  const box=$("#scroll"), near=box.scrollHeight-box.scrollTop-box.clientHeight<140
  $("#welcome").hidden=$("#starters").hidden=!!turns.length
  list.innerHTML=turns.map(t=>{
    let localBusy=false
    let steps=t.steps.map(step=>{
      const m=t.request.members[step.member]
      const local=step.state==="running"&&m.provider==="ollama"
      const waiting=local&&localBusy
      if(local)localBusy=true
      const counts=Number.isInteger(step.generated_tokens)?" · "+step.generated_tokens+" of "+step.output_cap+" local output tokens":""
      const note=waiting?"Waiting for the local model ahead of it":(step.note||step.state)+counts
      const timing=!Number.isFinite(step.started)?"":Number.isFinite(step.ended)?
        " · "+elapsed(step.started,step.ended):step.state==="running"&&!waiting?
        ' · <span data-elapsed="'+step.started+'">'+elapsed(step.started)+'</span>':""
      return '<div class="step '+step.state+'">'+ico(({done:"circle-check",running:"loader-circle",failed:"circle-alert"})[step.state]||"circle-stop")+'<div><b>'+esc(step.title)+'</b> · '+esc(displayName(m))+' / '+esc(m.model)+'<p>'+esc(note)+timing+'</p></div></div>'
    }).join("")
    const verifying=running(t)&&["app","build"].includes(t.request.mode)&&t.request.members?.[0]?.provider==="codex"&&t.steps.length===t.request.members.length&&t.steps.every(s=>s.state==="done")
    const stage=t.request.mode==="custom"?buildProgress(t):verifying?"Checking the draft and testing in a browser…":"Working"
    const local=t.steps.filter(s=>t.request.members[s.member]?.provider==="ollama").length
    const usage=t.request.protect_credits?'<p class="fine">'+(t.steps.length-local)+' online · '+local+' local · '+t.steps.filter(s=>s.state==="done").length+' completed. Counts show requests sent, not provider charges.</p>':""
    const log='<details class="steps" data-run="'+t.id+'" '+((running(t)||open.has(t.id)||t.error)?"open":"")+'><summary>'+esc(running(t)?t.state==="queued"?"Waiting to start":stage:t.state==="done"?"Team activity":t.state)+" · "+t.used+" of "+t.budget+" calls</summary>"+usage+steps+"</details>"
    return '<article><div class="user">'+esc(t.request.prompt)+'</div><div class="author"><img src="/assets/mark.svg" alt="">MATE<time>'+time(t.created)+'</time></div>'+log+
       (t.answer?'<div class="answer">'+reviewedAnswer(t,open)+'</div>':"")+(t.files.length?controls(t):"")+
       recovery(t)+
       (t.answer?'<button class="icon" aria-label="Copy answer" data-copy="'+t.id+'">'+ico("copy")+"</button>":"")+"</article>"
  }).join("")
  const project=latestProject()
  if(project&&!active){
    const article=list.querySelector('[data-run="'+project.id+'"]')?.closest("article")
    if(article)article.insertAdjacentHTML("beforeend",'<button class="secondary revise-button" data-do="revise">'+ico("square-pen")+'Request changes</button>')
  }
  if(near)box.scrollTop=box.scrollHeight
}
async function poll(initial=false){
  clearTimeout(timer)
  const token=++seq
  try{
    const [rows,items]=await Promise.all([api("/chats"),chat?api("/chats/"+chat):[]])
    if(token!==seq)return
    history=rows
    if(chat&&!items.length&&!rows.some(row=>row.chat===chat)){
      // A deletion in another tab must not leave the composer linked to that chat.
      try{if(localStorage.getItem("mate.chat")===chat)localStorage.removeItem("mate.chat")}catch{}
      drafts.delete(chat)
      briefs.delete(chat);revision=null
      if(prompt.value&&!drafts.has("new"))drafts.set("new",prompt.value)
      chat=null;native=false
      toast("This chat was deleted in another window. You can start a new chat.")
    }
    const changed=JSON.stringify(items)!==JSON.stringify(turns)
    turns=items;active=running(current());loaded=true
    if(initial||changed)renderTurns()
    else if(active)list.querySelectorAll("[data-elapsed]").forEach(e=>{e.textContent=elapsed(Number(e.dataset.elapsed))})
    renderHistory();sync()
    if(initial)$("#scroll").scrollTop=$("#scroll").scrollHeight
  }catch(e){
    if(token===seq)toast(e.message)
  }finally{
    if(token===seq&&!shell.classList.contains("locked"))timer=setTimeout(()=>poll(),active?1600:6500)
  }
}
async function openChat(id,afterSubmit=false){
  revision=null
  chat=id;active=false;loaded=false;turns=[]
  shell.classList.remove("menu")
  try{if(id)localStorage.setItem("mate.chat",id);else localStorage.removeItem("mate.chat")}catch{}
  prompt.value=drafts.get(id||"new")||""
  mode="auto";native=false;size();sync();renderTurns()
  await poll(true)
  if(!afterSubmit&&window.innerWidth>760)prompt.focus()
}
async function viewer(id){
  const data=await api("/runs/"+id+"/files")
  const names=Object.keys(data.files)
  const preview=hasPreview(data.mode)
  const recheck=preview?'<button class="secondary" id="recheck" title="Uses temporary data and no AI calls">'+ico("rotate-ccw")+'Test in browser</button>':data.mode==="custom"&&names.includes("schema.sql")?'<button class="secondary" id="recheck" title="Uses temporary data and no AI calls">'+ico("rotate-ccw")+'Test in Docker</button>':""
  const note=data.mode==="custom"?'<small class="fine">Review the files and test results before running the download.</small>':""
  show("Project files",note+'<div class="line"><select id="file" aria-label="View">'+(preview?'<option value="">Live preview</option>':"")+names.map(n=>'<option>'+esc(n)+'</option>').join("")+'</select>'+recheck+'</div><div class="review" id="recheck-result" role="status" hidden></div><div id="view"></div>',
       '<a class="primary btn" download href="/api/runs/'+id+'/download">'+ico("download")+"Download ZIP</a>","viewer")
  const field=$("#file")
  const button=$("#recheck"),result=$("#recheck-result")
  if(button)button.onclick=async()=>{
    button.disabled=true
    result.hidden=false
    result.textContent="Testing a fresh copy with temporary data. This uses no AI calls."
    try{
      const status=await api("/runs/"+id+"/browser-test","POST",{})
      const warnings=(status.source_issues||[]).filter(text=>!status.verification?.reasons?.includes(text))
      const notice=warnings.length?'<strong class="danger">Review before using real data</strong><ul class="issues">'+warnings.map(x=>'<li>'+esc(x)+'</li>').join("")+'</ul>':""
      const backend=status.backend_checks?.length?'<details><summary>Backend checks</summary><ul>'+status.backend_checks.map(text=>'<li>'+esc(text)+'</li>').join("")+'</ul></details>':""
      result.innerHTML=verificationReport(status.verification,"Retest",data.mode)+notice+backend+
        browserReport(status.browser||status,"retest",true,status.verification?.status)+"<small>Your project and original review are unchanged.</small>"
    }catch(e){result.textContent=e.message}
    finally{button.disabled=false}
  }
  field.onchange=()=>{
    $("#view").innerHTML=field.value||!preview?'<pre>'+esc(data.files[field.value])+'</pre>':
      (data.mode==="app"?'<p class="fine">This preview uses temporary records. Download and run Start.cmd for persistent SQLite storage.</p>':"")+
      '<iframe title="Project preview" sandbox="allow-scripts allow-forms" referrerpolicy="no-referrer" src="/api/runs/'+id+'/preview"></iframe>'
  }
  field.onchange()
}
function chooseMode(){
  if(latestProject()){
    if(revision){revision=null;sync();prompt.focus()}
    else toast("Use Request changes on the latest version to revise this project.")
    return
  }
  const text=prompt.value.trim()
  const suggestion=text?recommendOutput(text):null
  const reasons={app:"Your idea looks like it needs saved records.",build:"Your message describes a page people can visit.",code:"Your request calls for custom source files.",ask:"Start with a written response."}
  const options=Object.entries(modes).map(([id,[label,icon,detail]])=>{
    const active=id===mode
    if(id==="auto"&&suggestion)detail=modes[suggestion][0]+" · "+reasons[suggestion]
    return '<button class="choice '+(active?"selected":"")+'" data-mode="'+id+'" aria-pressed="'+active+'"><span class="output-symbol">'+ico(icon)+'</span><span>'+label+'<small>'+detail+'</small></span>'+
      (active?ico("circle-check"):"")+'</button>'
  })
  show("What should MATE make?",options[0]+'<h3>Choose a format</h3>'+options.slice(1).join(""),"","output-dialog")
}
async function find(library){
  let rows=history
  if(library)rows=await api("/library")
  show(library?"My files":"Search chats",'<input id="query" type="search" placeholder="Search…" aria-label="Search"><div id="results"></div>')
  $("#query").oninput=()=>{
    const term=$("#query").value.trim().toLowerCase()
    const hits=rows.filter(h=>h.title.toLowerCase().includes(term))
    $("#results").innerHTML=hits.map(h=>{
      const row='<button class="choice" '+(library?'data-view="'+h.id+'"':'data-chat="'+h.chat+'"')+'>'+ico(library?"files":"message-square")+'<span>'+esc(h.title)+'<small>'+new Date(h.created*1000).toLocaleString()+'</small></span></button>'
      return library?row:chatRow(h,row)
    }).join("")||'<p class="fine">'+(term?"No matches.":library?"Completed projects will appear here.":"No conversations yet.")+"</p>"
  }
  $("#query").oninput();$("#query").focus()
}
function settings(){
  show("Local workspace",'<p>Chat history, team activity and project versions stay on this PC. Approved models receive your request and relevant chat context.</p><p class="fine">API keys are encrypted for this Windows user. Your command-line tools manage their own sign-in.</p><button data-do="lock" class="secondary">'+ico("lock-keyhole")+'Lock this browser</button> <button data-do="quit" class="secondary">Quit MATE</button>')
}
const actions={
  revise:()=>{if(!active&&latestProject()){revision=latestProject().id;sync();prompt.focus()}},
  rail:()=>shell.classList.toggle(innerWidth<=780?"menu":"collapsed"),
  new:()=>openChat(null),team:()=>resumeTeam()||plan(),mode:chooseMode,search:()=>find(false),library:()=>find(true),
  connections:()=>connect(),settings,skills:library,
  delete:()=>confirmDelete(chat),
  erase:eraseChat,
  cancel:close,
  lock:async()=>{await api("/lock","POST",{});location.reload()},
  quit:async()=>{await api("/quit","POST",{});clearTimeout(timer);document.body.innerHTML="<main><p>MATE has closed. Open MATE.exe to return.</p></main>"}
}
document.addEventListener("click",safeAsync(async e=>{
  const b=e.target.closest("button")
  if(!b||b.disabled)return
  const d=b.dataset
  if(d.do&&actions[d.do]){
    if(d.do!=="rail")shell.classList.remove("menu")
    await actions[d.do](b)
  }else if(d.remove)confirmDelete(d.remove)
  else if(d.chat){close();await openChat(d.chat)}
  else if(d.mode){mode=d.mode;close();sync();prompt.focus()}
  else if(d.example){mode=d.example;if(!prompt.value){prompt.value=examples[mode];prompt.oninput()}sync();prompt.focus()}
  else if(d.view)await viewer(d.view)
  else if(d.copy){await navigator.clipboard.writeText(turns.find(t=>t.id===d.copy).answer);toast("Copied")}
  else if(d.repair||d.keep){
    const t=turns.find(t=>t.id===(d.repair||d.keep))
    if(!t?.batch_repair)return
    b.disabled=true
    const card=b.closest("section")
    const status=card.querySelector('[role="status"]'),error=card.querySelector('[role="alert"]')
    if(error)error.hidden=true
    if(d.repair&&status){
      status.textContent="Checking Codex availability and submitting your decision…"
      status.hidden=false
    }
    try{
      await api("/runs/"+t.id+"/repair","POST",{digest:t.batch_repair.digest,approve:!!d.repair})
      await poll()
    }catch(e){
      if(!error||!card.isConnected)throw e
      error.textContent=e.message
      error.hidden=false
    }finally{
      if(status)status.hidden=true
      b.disabled=false
    }
  }
  else if(d.resume||d.stop){
    const t=turns.find(t=>t.id===(d.resume||d.stop))
    b.disabled=true
    try{
      await api("/runs/"+t.id+(d.resume?"/resume":"/stop"),"POST",d.resume?{extra:t.extra,retry_online:t.retry_online,repair_files:t.repair_files}:{})
      await poll()
    }finally{b.disabled=false}
  }
}))
document.addEventListener("keydown",e=>{
  if(dialog.open||!loaded)return
  if(e.key==="Escape")shell.classList.remove("menu")
  if(e.ctrlKey&&e.key.toLowerCase()==="k"){e.preventDefault();find(false)}
  if(e.ctrlKey&&e.shiftKey&&e.key.toLowerCase()==="o"){e.preventDefault();openChat(null)}
})
setup(async()=>{
  await restoreTeam()
  let saved=null
  try{saved=localStorage.getItem("mate.chat")}catch{}
  const rows=await api("/chats")
  await openChat(rows.some(x=>x.chat===saved)?saved:null,true)
},sync)
