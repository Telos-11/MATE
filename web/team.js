import {localDownloads} from "./downloads.js"
import {skillOptions,mountSkills} from "./skills.js"
import {isLegacy,label,levels,member,modelsOf,usable,cooling,issue,verified,suggestTeam,replacements,requestsLocalOnly,codexLocalTeam,withLocalAdvisors} from "./roster.js"
const $=s=>document.querySelector(s)
export const dialog=$("#dialog")
const inner=$("#dialog-inner")
export const profiles=[]
export const ico=id=>'<svg class="ico" aria-hidden="true"><use href="/assets/icons.svg#'+id+'"/></svg>'
export const avatar=id=>'<span class="avatar '+id+'">'+ico(({codex:"code-xml",claude:"sparkles",copilot:"bot",agy:"orbit",ollama:"cpu",openai:"brain-circuit",anthropic:"sparkles",gemini:"sparkles",zai:"brain-circuit",deepseek:"sparkles"})[id.replace(/_local$/,"")]||"zap")+'</span>'
export const esc=value=>String(value??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c])
let reset,sync,unlocked=false,timeout,discover,returnToTeam
const note=$("#toast")
export function toast(message){
  note.textContent=message;note.hidden=false
  ;(dialog.open?inner:document.body).append(note)
  clearTimeout(timeout);timeout=setTimeout(()=>note.hidden=true,6000)
}
export function resumeTeam(){
  if(!returnToTeam)return false
  const restore=returnToTeam
  returnToTeam=null
  restore()
  return true
}
export function close(){
  if(resumeTeam())return
  if(dialog.open)dialog.close()
  document.body.append(note);note.hidden=true;inner.replaceChildren()
}
export function show(title,body,footer="",cls=""){
  document.body.append(note);note.hidden=true
  dialog.className=cls
  inner.innerHTML='<header><h2 id="dialog-title">'+esc(title)+'</h2>'+(cls==="login"?"":'<button id="close" aria-label="Close" class="icon">'+ico("x")+"</button>")+'</header><section>'+body+'</section>'+(footer?"<footer>"+footer+"</footer>":"")
  dialog.setAttribute("aria-labelledby","dialog-title")
  if($("#close"))$("#close").onclick=close
  if(!dialog.open)dialog.showModal()
}
dialog.oncancel=e=>{e.preventDefault();if(unlocked)close()}
dialog.onclick=e=>{if(unlocked&&e.target===dialog)close()}
export async function api(path,method="GET",data){
  let r
  try{r=await fetch("/api"+path,{method,headers:{"Content-Type":"application/json","X-Mate":"1"},body:data?JSON.stringify(data):undefined})}
  catch{throw Error("MATE is offline. Open MATE.exe to reconnect.")}
  const value=await r.json().catch(()=>({}))
  if(r.status===401&&unlocked){unlocked=false;login()}
  if(!r.ok)throw Error(value.error||"MATE couldn’t complete that action.")
  return value
}
function protect(fn){
  return async e=>{
    const btn=e.currentTarget
    btn.disabled=true
    try{await fn(btn)}catch(err){toast(err.message)}
    finally{btn.disabled=false}
  }
}
function legacyTeam(){
  try{
    const t=JSON.parse(localStorage.getItem("mate.v1.team"))
    if(Array.isArray(t?.members)&&t.members.length&&t.members.length<=9&&Number.isInteger(t.limit)&&
      t.members.every(m=>(profile(m.provider)||isLegacy(m.provider))&&typeof m.model==="string"))return {members:t.members,limit:t.limit}
  }catch{}
  return null
}
export async function saveTeam({members,limit}){
  const {team}=await api("/team","PUT",{members,limit})
  try{localStorage.setItem("mate.v1.team",JSON.stringify(team))}catch{}
  return team
}
export async function chosen(){
  const {team}=await api("/team")
  if(team)return team
  return legacyTeam()
}
function login(){
  returnToTeam=null
  $("#shell").classList.add("locked")
  show("Connect this browser",'<img src="/assets/flight.svg" alt=""><p>Open <b>MATE.exe</b> to sign in automatically. For a different browser, run <b>Pair browser.cmd</b> and enter its one-time code.</p><form id="unlock"><input aria-label="One-time code" id="code" placeholder="Enter pairing code" required autocomplete="one-time-code"><button class="primary">Connect to MATE</button></form>',"","login")
  $("#unlock").onsubmit=async e=>{
    e.preventDefault()
    try{await api("/unlock","POST",{code:$("#code").value});location.reload()}catch(err){toast(err.message)}
  }
}
async function load(wait=true){
  const result=await api("/providers")
  profiles.splice(0,profiles.length,...result.providers)
  if(unlocked)sync()
  clearTimeout(discover)
  if((result.refreshing||result.downloading)&&wait)discover=setTimeout(async()=>{
    try{
      const previous=JSON.stringify(profiles)
      await load()
      if(previous!==JSON.stringify(profiles)&&dialog.open&&$("#provider-list")&&!inner.querySelector("input")&&!inner.querySelector("button:disabled")){
        const y=inner.querySelector("section").scrollTop
        connect()
        inner.querySelector("section").scrollTop=y
      }
    }catch(e){toast(e.message)}
  },result.refreshing?1600:12000)
}
export async function setup(ready,onchange){
  reset=ready;sync=onchange
  const fragment=new URLSearchParams(location.hash.slice(1))
  const code=fragment.get("pair")
  if(location.hash)history.replaceState(null,"","/")
  try{
    if(code)await api("/unlock","POST",{code})
    await load()
    unlocked=true;$("#shell").classList.remove("locked")
    await reset()
    if(fragment.has("connections"))connect()
  }catch(e){login();if(code)toast(e.message)}
}
const profile=k=>profiles.find(p=>p.id===k)
function opts(list,value){
  return list.map(x=>'<option value="'+esc(x)+'"'+(value===x?" selected":"")+'>'+esc(x)+"</option>").join("")
}
export function suggested(){
  return suggestTeam(profiles)
}
export function recommended(text,mode){
  return suggestTeam(profiles,text,mode)
}
function savedProfile(key){
  return profile(key)||{id:key,label:key,local:isLegacy(key),state:"Unavailable",models:[],efforts:["default"]}
}

const loginActive=state=>["starting","waiting","verifying"].includes(state)
function authLink(id,value){
  try{
    const u=new URL(value)
    if(u.protocol!=="https:"||u.username||u.password||u.port)return null
    if(id==="copilot"&&u.hostname==="github.com"&&u.pathname==="/login/device")return "https://github.com/login/device"
    if(id==="claude"&&["claude.ai","console.anthropic.com","platform.claude.com"].includes(u.hostname)&&u.pathname==="/oauth/authorize")return u.href
  }catch{}
  return null
}
function signin(p,retry=false){
  const github=p.id==="copilot",path="/providers/"+p.id+"/login"
  const vendor=github?"GitHub":"Claude"
  show("Connect "+p.label,
    '<div id="signin-panel"><div class="signin-head">'+avatar(p.id)+'<div role="status" aria-live="polite"><b id="signin-state"></b><p id="signin-message"></p></div></div>'+
    '<div id="device-pair" hidden><p class="fine">Enter this one-time code on GitHub</p><div class="device-row"><code id="device-code"></code><button id="device-copy" class="secondary">'+ico("copy")+'Copy</button></div><span id="device-expiry" class="fine"></span></div>'+
    '<a class="primary btn" id="signin-link" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer" hidden>Open '+vendor+ico("external-link")+'</a>'+
    '<p id="signin-hint" class="fine"></p></div>',
    '<button id="signin-back">'+ico("arrow-left")+'Connections</button><button class="secondary" id="signin-cancel" hidden>Cancel sign-in</button>'+
    '<button id="signin-retry" class="primary" hidden>Try again</button><button id="signin-team" class="primary" data-do="team" hidden>My team'+ico("arrow-right")+'</button>',"provider-dialog")
  const panel=$("#signin-panel")
  const current=()=>dialog.open&&panel.isConnected
  let timer,stopping=false,signature=""
  const labels={starting:"Starting sign-in…",waiting:"Waiting for "+vendor,verifying:"Checking the connection…",verified:p.label+" is ready",cancelled:"Sign-in cancelled",failed:"Couldn’t connect",idle:"No sign-in in progress"}
  function render(info){
    if(!current())return
    const state=Object.hasOwn(labels,info.state)?info.state:"failed"
    const waiting=state==="waiting",verified=state==="verified",active=loginActive(state)
    const code=waiting&&github&&/^[A-Za-z0-9]{4}-[A-Za-z0-9]{4}$/.test(info.code)?info.code:""
    const href=waiting?authLink(p.id,info.url):null
    const key=JSON.stringify([state,info.message,code,href])
    if(signature!==key){
      signature=key
      panel.dataset.state=state
      $("#signin-state").textContent=labels[state]
      $("#signin-message").textContent=info.message||(verified?"The model replied through MATE.":"")
      $("#device-pair").hidden=!code
      $("#device-code").textContent=code
      const link=$("#signin-link")
      link.hidden=!href
      if(href)link.href=href
      else link.removeAttribute("href")
      $("#signin-cancel").hidden=!active
      $("#signin-retry").hidden=active||verified
      $("#signin-team").hidden=!verified
      $("#signin-hint").textContent=verified?"Choose My team to include "+p.label+" in your next request.":
        !active?"You can retry here or return to Connections.":
        state==="verifying"?"MATE is sending one short request to confirm access.":
        github?"Only enter this code at github.com/login/device. Check that the app is GitHub Copilot CLI before you approve.":
        "Complete authorization in the browser that Claude Code opens. Return here to check the result."
    }
    const seconds=Math.max(0,Math.ceil(Number(info.expires_at)-Date.now()/1000))
    $("#device-expiry").textContent=code&&seconds?"Expires in "+Math.floor(seconds/60)+":"+String(seconds%60).padStart(2,"0"):""
  }
  async function update(info){
    if(!current()||stopping)return
    render(info)
    if(loginActive(info.state)){
      timer=setTimeout(async()=>{
        if(!current()||stopping)return
        try{await update(await api(path))}catch(e){if(!stopping)render({state:"failed",message:e.message})}
      },1300)
    }else{
      try{await load()}catch(e){if(current())toast(e.message)}
    }
  }
  $("#device-copy").onclick=protect(async()=>{
    const code=$("#device-code").textContent
    if(!code)return
    try{await navigator.clipboard.writeText(code);if(current())toast("Code copied")}
    catch{if(current())toast("Select the code and copy it manually.")}
  })
  $("#signin-back").onclick=connect
  $("#signin-retry").onclick=()=>signin(p,true)
  $("#signin-cancel").onclick=protect(async()=>{
    stopping=true
    clearTimeout(timer)
    try{
      const info=await api(path+"/cancel","POST",{})
      stopping=false
      await update(info)
    }catch(e){render({state:"failed",message:e.message})}
  })
  async function start(){
    render({state:"starting",message:"Checking "+p.label+" on this PC."})
    $("#signin-cancel").disabled=true
    try{
      const snapshot=await api(path)
      if(!current())return
      const info=loginActive(snapshot.state)||(!retry&&snapshot.state==="verified"&&p.state==="Signed in")?
        snapshot:await api(path,"POST",{})
      await update(info)
    }catch(e){render({state:"failed",message:e.message})}
    finally{if(current())$("#signin-cancel").disabled=false}
  }
  start()
}
// Keep the dialog responsive to a sign-in that finishes while its panel is closed.
async function watchSignins(list){
  const present=()=>dialog.open&&list.isConnected
  let pending=false,changed=false
  await Promise.all(["copilot","claude"].map(async id=>{
    const b=list.querySelector('[data-action="login"][data-p="'+id+'"]')
    if(!b)return
    try{
      const info=await api("/providers/"+id+"/login")
      if(!present())return
      const busy=loginActive(info.state)
      const test=b.parentElement.querySelector('[data-action="test"]')
      if(test)test.disabled=busy
      if(busy){
        pending=true
        b.textContent="Resume"
        b.parentElement.querySelector("small").textContent=info.state==="verifying"?"Checking access…":"Sign-in in progress"
      }else if(b.textContent==="Resume")changed=true
    }catch{}
  }))
  if(!present())return
  if(changed&&!list.querySelector("input")){
    try{await load();if(present()&&!list.querySelector("input"))connect()}catch(e){if(present())toast(e.message)}
  }else if(pending)setTimeout(()=>{if(present())watchSignins(list)},2000)
}
// Connection checks have their own selection, independent of the saved team.
const testSelections=new Map()
export function connect(){
  const providers=profiles.filter(p=>!isLegacy(p.id)).map(p=>{
    const testable=[...new Set([...p.models,...(p.unavailable_models||[])])]
    const testing=(p.usable||p.login||p.state==="Key rejected")&&testable.length>0
    const count=modelsOf(p).length
    const detail=cooling(p)?"Rate limited until "+new Date(p.retry_at*1000).toLocaleTimeString():
      p.local?(p.usable?count+" installed · "+(p.verified_models||[]).filter(id=>modelsOf(p).includes(id)).length+" verified":p.state):
      p.api?p.state:p.state+" · Command line"
    const button=(action,name)=>'<button class="secondary" data-action="'+action+'" data-p="'+p.id+'">'+name+'</button>'
    const prior=testSelections.get(p.id)
    const selected=testable.includes(prior)?prior:member(p).model
    const options=testable.map(id=>'<option value="'+esc(id)+'"'+(id===selected?' selected':'')+'>'+esc(id)+
      (p.unavailable_models?.includes(id)?" · Retest":verified(p,id)?" · Verified":"")+'</option>').join("")
    const testModel=testing&&testable.length>1?'<select aria-label="Test model for '+esc(label(p))+'" id="test-model-'+p.id+'">'+options+'</select>':""
    return '<div class="line">'+avatar(p.id)+'<div><b>'+esc(label(p))+'</b><small>'+esc(detail)+'</small>'+testModel+'</div>'+
      (testing?button("test","Test"):"")+
      (p.login?button("login",["claude","copilot"].includes(p.id)&&p.state==="Verified"?"Reconnect":"Sign in"):p.api?button("key",p.state==="Add key"?"Add key":"Manage key"):"")+'</div>'
  }).join("")
  show("Connections",'<button class="secondary" id="local-models">'+ico("download")+'Local models</button><p class="fine">Ollama runs downloaded models on this PC. Claude Code and GitHub Copilot use your hosted accounts. Hosted tests send one short request. Local tests retry once if needed.</p><div id="provider-list">'+providers+'</div><p class="fine">Each provider sets its own access, available models and rate limits. Keys you save here are encrypted for this Windows user.</p>',
    '<button class="secondary" id="refresh">'+ico("refresh-cw")+'Refresh</button><button class="primary" data-do="team">My team</button>')
  watchSignins($("#provider-list"))
  for(const p of profiles){
    const field=$("#test-model-"+p.id)
    if(field)field.onchange=()=>testSelections.set(p.id,field.value)
  }
  $("#local-models").onclick=()=>localDownloads({show,api,load,connect,esc,toast})
  $("#refresh").onclick=protect(async()=>{await api("/providers/refresh","POST",{});await load();connect();toast("Checking available models…")})
  for(const b of inner.querySelectorAll("[data-p]")){
    const p=profile(b.dataset.p)
    b.onclick=protect(async btn=>{
      if(b.dataset.action==="login"){
        if(p.id==="claude"||p.id==="copilot")return signin(p)
        await api("/providers/"+p.id+"/login","POST",{})
        toast("Complete sign-in in the provider window, then click Refresh.")
      }else if(b.dataset.action==="test"){
        const selected=$("#test-model-"+p.id)?.value||p.models[0]||p.unavailable_models?.[0]
        btn.textContent="Testing…"
        try{
          await api("/test","POST",member(p,"Auto",selected))
          await load()
          if(btn.isConnected){connect();toast(label(p)+" · "+selected+" replied.")}
        }catch(err){await load();if(btn.isConnected)connect();throw err}finally{btn.textContent="Test"}
      }else{
        const form=document.createElement("form")
        form.className="key"
        form.innerHTML='<input type="password" required autocomplete="off" aria-label="API key" maxlength="4096" placeholder="Paste a key"><button class="primary">Save</button><button type="button" class="secondary">Clear saved key</button>'
        inner.querySelector("form")?.remove()
        btn.parentElement.append(form)
        const input=form.querySelector("input")
        input.focus()
        async function update(value){
          input.value=""
          try{await api("/providers/"+p.id+"/key","PUT",{value});await load();connect();toast(value?"Key encrypted and saved.":"Stored key cleared. Environment keys remain available.")}
          catch(e){toast(e.message)}
        }
        form.onsubmit=e=>{e.preventDefault();update(input.value)}
        form.lastChild.onclick=()=>update("")
      }
    })
  }
}
const teamRoles={
  Coordinator:["workflow","Plans the work and scores the result"],
  Lead:["workflow","Plans and combines the work"],
  Auto:["sparkles","Gets a task from the lead"],
  Design:["layout-template","Shapes the look and layout"],
  Engineering:["code-xml","Handles logic and interactions"],
  Research:["book-open","Checks facts and content"],
  Quality:["clipboard-check","Checks requirements and edge cases"],
  Strategy:["compass","Maps the user journey"]
}
const maxMembers=9
const customRoles=[
  ["Coordinator","Plans assignments and can score the final source","workflow"],
  ["Backend","Python server and API","code-xml"],
  ["Interface","HTML and CSS","layout-template"],
  ["Interactions","JavaScript and API integration","panels-top-left"],
  ["Database","SQLite schema","database"],
  ["Functionality advisor","Reviews the data flow and edge cases","clipboard-check"],
  ["Design advisor","Reviews layout and usability","compass"]
]
export function teamForm({members,limit,native,mode,modeName,text,brief={},hasContext,save,expanded=-1,advanced=false}){
  const approve=!!text
  const custom=approve&&mode==="custom"
  const manageable=custom||(approve&&mode==="code")
  const planCopy=custom?"Four local builders and two independent advisors. MATE tests the app. Choose a local review in advanced settings to skip the online score.":"Four local specialists. MATE divides large assignments into single files and saves each result."
  const localBuilders=()=>codexLocalTeam(profiles,members[0],custom)
  const withAdvisors=()=>withLocalAdvisors(profiles,members,custom)
  const advisorButton='<button id="advisors" hidden>Add 2 local advisors</button>'
  const answers=Object.entries(brief||{}).filter(([,value])=>value)
  const summary=answers.map(([question,answer])=>'<p><b>'+esc(question)+'</b> '+esc(answer)+'</p>').join("")
  const questionText=[text,...answers.map(([,value])=>value)].join("\n")
  const localRequested=approve&&requestsLocalOnly(questionText)
  const localTeam=()=>suggestTeam(profiles,"","auto",true)
  show(approve?"Review this request":"My team",
    (approve?'<div class="summary"><b>'+esc(modeName)+'</b><p>'+esc(text)+'</p>'+(summary?'<details><summary>Project brief · '+answers.length+(answers.length===1?' answer':' answers')+'</summary>'+summary+'</details>':"")+'</div>':"")+
    (manageable?'<div class="manager-pick"><div><strong>Let MATE choose</strong><p>'+planCopy+'</p><p id="managed-cost" aria-live="polite"></p></div><button id="managed" type="button">Choose team</button><details hidden id="routing-reasons"><summary>Why these models?</summary><p>MATE compares the whole team so the same model won’t take two roles. Counts cover recent work on this PC.</p><ul></ul></details></div>':"")+
    '<p class="fine team-note" id="role-note"></p>'+
    '<div class="presets" aria-label="Choose a team">'+(custom?"":approve?'<button id="recommend">'+ico("sparkles")+'Match to brief</button>':'<button id="autoTeam">'+ico("sparkles")+'Suggested team</button>')+
      '<button id="codex-local">Codex + 4 local</button>'+
      (custom?advisorButton:usable(profile("ollama"))?'<button id="offline">Local only</button>':"")+'</div>'+
    '<div class="team-notice" id="local-warning" hidden><span role="status"></span>'+
      '<label class="check"><input type="checkbox" id="allow-hosted">Allow the listed online providers for this request</label></div>'+
    '<div class="team-notice" id="team-notice" hidden><p class="fine" role="status"></p><button id="replace-local" class="secondary" hidden>Use verified local models</button></div>'+
    '<div id="members"></div>'+
    '<div class="team-tools"><button id="add" aria-describedby="team-size"></button>'+(custom?"":advisorButton)+'<button id="solo">Lead only</button><button class="dialog-link" data-do="connections">'+ico("plug")+'Connections</button></div>'+
    '<p class="fine" id="team-size"></p>'+
    (approve?'<label class="check" id="backup-label"><input type="checkbox" id="backups" checked><span>Let another local model on this team take over an unfinished task</span></label><p class="fine" id="recovery-info"></p><button type="button" id="reserve" class="secondary">Allow 2 extra calls for recovery</button>':"")+
    (custom?'<label class="check"><input id="isolated" type="checkbox" checked><span>Test the app in Docker with temporary data and no internet access</span></label>':"")+
    (manageable?'<label class="check" id="protect-label" hidden><input id="protected" type="checkbox"><span>Protect credits · Only local models can retry. Allow up to 6 extra local requests.</span></label>':"")+
    (manageable&&custom?'<label class="check" id="local-review-label" hidden><input id="local-review" type="checkbox"><span>Review on this PC · Use both local advisors and automatic checks. Skip the online score.</span></label>':"")+
    (approve?skillOptions(mode!=="ask"):"")+
    '<details id="advanced"'+(advanced?" open":"")+'><summary>'+ico("settings-2")+'Advanced<span id="estimate" aria-live="polite"></span>'+ico("chevron-down")+'</summary>'+
    '<p class="fine" id="usage-details"></p>'+
    '<label class="limit">Maximum AI calls per message<input type="number" aria-label="Call limit" aria-describedby="usage-details" id="cap" value="'+esc(limit)+'" min="1" max="18"></label>'+
    '<p class="fine">A call is one request MATE sends to a model. Some tools use multiple turns per call. This limit does not cap charges.</p></details>'+
    '<label id="native-label" class="check"><input id="native" type="checkbox"><span id="native-action"></span></label>'+
    '<p class="fine" id="native-info" hidden></p>',
    '<p id="consent" class="fine"></p><button id="back">'+(approve?"Edit message":"Cancel")+'</button><button class="primary" id="apply">'+(approve?"Approve and run":"Save team")+ico(approve?"arrow-up-right":"check")+'</button>',"team-dialog")
  const list=$("#members"),cap=$("#cap"),allow=$("#native")
  const guides=approve?mountSkills():null
  const hosted=$("#allow-hosted"),warning=$("#local-warning")
  const conflict=()=>localRequested&&members.some(m=>!savedProfile(m.provider).local)
  const coordinator=()=>members[0]?.provider==="codex"
  const studioApp=()=>coordinator()&&approve&&mode==="app"&&!hasContext
  const localReview=()=>!!$("#local-review")?.checked
  const minimum=()=>members.length<2&&!coordinator()?1:Math.max(3,members.length+(localReview()?0:1))
  const choices=i=>profiles.filter(p=>usable(p)&&(!i||p.id!=="codex"))
  function displayIssue(m){
    return issue(savedProfile(m.provider),m.model)
  }
  function structureIssue(){
    if(custom&&(!coordinator()||members.length<5||members.length>7))return "Choose Codex + 4 local or configure Codex, four builders and up to two advisors."
    if(members.some((m,i)=>i&&m.provider==="codex"))return "Codex belongs in the first slot as coordinator. Choose another specialist."
    if(coordinator()&&members.length<2)return "Codex assigns and reviews work. Add at least one specialist to create the output."
    if(members.some(m=>isLegacy(m.provider)))return "Legacy clients used downloaded Ollama models. Choose a new connection for each legacy slot."
    return ""
  }
  function describe(){
    const lead=profile(members[0]?.provider)
    const showNative=lead?.native&&!coordinator()&&mode!=="ask"&&approve&&!custom
    $("#native-action").textContent="Let "+lead?.label+" edit files directly"
    $("#native-info").textContent="Uses a temporary project folder. Only file tools are requested. Access depends on the installed CLI. Approve only trusted tasks."
    $("#native-label").hidden=!showNative
    $("#native-info").hidden=!showNative||!allow.checked
    guides?.describe(showNative&&allow.checked,members.map((m,i)=>(custom?customRoles[i]?.[0]:(i?"Specialist "+i:"Lead"))+" · "+m.model))
    const n=members.length-1
    if($("#local-review")){
      const enabled=n===6&&coordinator()&&members.slice(1).every(m=>m.provider==="ollama")&&$("#protected").checked&&$("#backups").checked&&$("#isolated").checked
      $("#local-review-label").hidden=!enabled
      if(!enabled)$("#local-review").checked=false
    }
    const work=custom&&n>=4?"4 builders"+(n===4?"":" + "+(n-4)+(n===5?" advisor":" advisors")):
      studioApp()&&n>4?"4 specialists + "+(n-4)+(n===5?" advisor":" advisors"):n===1?"1 specialist":n+" specialists"
    const uses=minimum()+" AI "+(minimum()===1?"call":"calls")
    $("#role-note").textContent=custom?
      "Codex plans and reviews. Four builders write the app from scratch. MATE tests it before the review.":
      coordinator()?
      (mode==="app"&&approve?"Codex assigns the work. Specialists choose fields, design, copy and actions. MATE builds the app with Python and SQLite.":
      "Codex divides the work. Each specialist takes one part. MATE brings it together for Codex to review."):
      (n>0?"The lead assigns tasks and combines the results. Local models take turns on this PC.":"Choose a model to handle the whole message or add specialists to share the work.")
    if(approve&&["app","build"].includes(mode))$("#role-note").textContent+=" Browser checks run locally at no extra AI cost."
    const localCalls=members.filter(m=>savedProfile(m.provider).local).length+(lead?.local&&n>0?1:0)
    const breakdown=localCalls&&localCalls<minimum()?" · "+(minimum()-localCalls)+" online, "+localCalls+" local":""
    $("#estimate").textContent=n<0?"Choose a lead":coordinator()&&n===0?"Add a specialist":uses+" planned"
    cap.min=minimum()
    if(manageable){
      const eligible=coordinator()&&n>=(custom?4:1)&&members.slice(1).every(m=>m.provider==="ollama")&&(!custom||$("#isolated").checked)&&$("#backups").checked
      $("#protect-label").hidden=!eligible
      if(!eligible)$("#protected").checked=false
      if($("#protected").checked){
        if(!cap.disabled)cap.dataset.previous=cap.value
        cap.value=minimum()+6
        cap.disabled=true
      }else if(cap.disabled){
        cap.disabled=false
        cap.value=Math.max(minimum(),Number(cap.dataset.previous))
      }
    }
    const spare=Math.max(0,(cap.valueAsNumber||0)-minimum())
    const recovery=approve&&(!showNative||!allow.checked)
    if(approve){
      $("#backup-label").hidden=!recovery||!members.some(m=>m.provider==="ollama")||n<1
      $("#recovery-info").textContent=recovery?"Completed steps are saved. "+(spare?"MATE can resume after a usage limit using up to "+spare+" extra "+(spare===1?"call":"calls")+" within your limit.":"If a call fails, MATE will ask before spending more."):"Direct file editing cannot resume automatically."
      $("#reserve").hidden=!recovery||!!spare
      if(manageable&&$("#protected").checked)$("#recovery-info").textContent=(custom?"MATE checks Docker and the browser before starting. ":"MATE reserves time for scoring and saves local files separately. ")+"Only local jobs can retry. If a Codex call fails, MATE stops before spending again."
    }
    $("#usage-details").textContent=(n>0?"1 plan + "+work+(localReview()?"":" + 1 "+(coordinator()?"review":"final answer"))+" = "+uses+breakdown+". ":"")+
      (coordinator()?"Extra calls cover interrupted assignments. Only the approved team can receive work.":"A new project can use up to two extra calls to fix invalid output, within your limit.")
    $("#estimate").classList.toggle("danger",cap.valueAsNumber<minimum())
    const external=[...new Set(members.map(m=>savedProfile(m.provider)).filter(p=>!p.local).map(p=>p.label))]
    warning.hidden=!conflict()
    warning.querySelector("span").textContent="Your request mentions local use only. This team includes "+external.join(", ")+". "+
      (custom?"Custom apps require Codex online. Go back and choose Built-in records to use only local models.":$("#offline")?"Choose Local only to keep this request on your PC.":"Open Connections to add a local model.")
    $("#consent").textContent=!approve?"You’ll approve each message before MATE sends it.":
      (!members.length?"Choose a lead.":(coordinator()?uses+(spare?" planned · "+cap.value+" max":""):"Up to "+(cap.value||0)+" AI calls")+" · "+(external.length?external.join(", ")+" may receive your request"+(hasContext?", history and project files":"")+" and drafts online. Charges may apply.":"Local models only."))
    const signature=rows=>JSON.stringify(rows.map(m=>[m.provider,m.model,m.specialty]))
    const current=signature(members)
    if(manageable){
      const managed=$("#managed"),chosen=managed.dataset.chosen===current&&$("#protected").checked&&$("#skills").checked
      managed.textContent=chosen?"Team selected":"Choose team"
      managed.setAttribute("aria-pressed",String(chosen))
      const windows=profile("codex")?.usage?.filter(w=>!w.reset||w.reset>Date.now()/1000)||[]
      const availability=windows.length?"Last Codex check · "+Math.min(...windows.map(w=>100-w.used))+"% left in the tightest usage window.":"Usage unavailable. The request limit still applies."
      $("#managed-cost").textContent=chosen?(localReview()?"1 online request":"Up to 2 online requests")+" · "+n+" local + 6 spare. "+availability:"Codex plans online. MATE ranks verified local models using recent results on this PC."
      if(localReview()){
        $("#role-note").textContent="Codex plans once. MATE tests the app and two local advisors review the results."
        $("#consent").textContent=uses+" planned · "+cap.value+" max · Codex receives your request"+(hasContext?", history and project context":"")+" online for planning. New files and advisor notes stay on this PC."
      }
      const why=$("#routing-reasons"),matches=profile("ollama")?.recommendations||[]
      why.hidden=!chosen||!custom||!matches.length||matches.some((m,i)=>m.model!==members[i+1]?.model)
      if(!why.hidden)why.querySelector("ul").innerHTML=matches.map((m,i)=>{
        const attempts=(m.accepted||0)+(m.failed||0)
        const basis=attempts?m.accepted+" of "+attempts+" accepted"+(m.limits?" · "+m.limits+" hit the output limit":""):"Role match · no past results yet"
        return '<li><strong>'+esc(customRoles[i+1][0])+'</strong> · '+esc(m.model)+'<small>'+esc(basis)+'</small></li>'
      }).join("")
      if(chosen)$("#role-note").textContent="Check each role below or approve this team as it is."
      const limits=profile("ollama")?.limits||{}
      const risky=members.slice(1).filter(m=>m.provider==="ollama"&&limits[m.model])
      if(!custom&&risky.length)$("#role-note").textContent+=" Recent code tasks hit output limits on "+risky.map(m=>m.model).join(", ")+"."
    }
    let matched=false
    for(const [id,team] of [["codex-local",localBuilders()],["offline",localTeam()],["autoTeam",suggested()],["recommend",recommended(questionText,mode)]]){
      const button=$("#"+id)
      if(!button)continue
      const selected=!matched&&!!team.length&&signature(team)===current
      matched ||= selected
      button.setAttribute("aria-pressed",String(selected))
    }
    const full=members.length>=(custom?customRoles.length:maxMembers)
    const paired=custom&&coordinator()&&members.length===7
    $("#advisors").hidden=!paired&&(!(custom||studioApp())||!withAdvisors())
    if(custom){
      $("#advisors").textContent=paired?"Remove both advisors":"Add 2 local advisors"
      $("#advisors").setAttribute("aria-pressed",String(paired))
    }
    $("#add").hidden=full
    $("#add").disabled=!choices(members.length).length
    $("#team-size").textContent=custom?"Advisors check the work after testing. Each adds one AI call and cannot edit files.":
      full?"All 8 specialist slots are in use. Open a role to replace or remove it.":
      studioApp()&&members.length>=5?"Four specialists build the app. Each extra advisor reviews the result after testing and uses one AI call.":
      "Give each specialist a separate task. Each adds one AI call and can take more time."
    $("#solo").hidden=custom||coordinator()||members.length<2
    const problem=structureIssue()
    const missing=members.filter(displayIssue)
    const next=missing.length&&!(custom&&displayIssue(members[0]))?replacements(members,profiles):null
    const notice=$("#team-notice")
    notice.hidden=!problem&&!missing.length
    notice.querySelector("p").textContent=(problem||"Check the highlighted connections before running.")+
      (next?" Replace "+missing.length+" affected "+(missing.length===1?"slot":"slots")+" in this draft with verified Ollama models.":missing.length?" Open Connections to test models or replace the affected slots manually.":"")
    $("#replace-local").hidden=!next
    $("#apply").disabled=!members.length||!!problem||(approve&&!!missing.length)||(conflict()&&!hosted.checked)
  }
  function render(openIndex=-1){
    allow.checked=false
    hosted.checked=false
    list.replaceChildren()
    members.forEach((m,i)=>{
      const p=savedProfile(m.provider)
      const row=document.createElement("details")
      row.className="card"
      row.name="team-member"
      row.open=i===openIndex
      const role=()=>i?m.specialty:coordinator()?"Coordinator":"Lead"
      const options=profiles.filter(c=>!isLegacy(c.id)&&(!i||c.id!=="codex"))
      if(!options.some(c=>c.id===m.provider))options.unshift(p)
      const available=options.map(c=>'<option '+(c.id===m.provider?"selected":"")+(!usable(c)||(i&&c.id==="codex")?" disabled":"")+' value="'+esc(c.id)+'">'+esc(label(c))+'</option>').join("")
      const legacy=isLegacy(p.id)
      const models=legacy?[m.model]:[...new Set([...modelsOf(p),m.model])]
      const locked=legacy?" disabled":""
      row.innerHTML='<summary class="member-toggle"><span class="member-icon"></span><span class="member-role"><b></b><small></small></span>'+
        '<span class="member-model"><b></b><small></small></span>'+ico("chevron-down")+'</summary>'+
        '<div class="member-edit"><div class="member-options">'+
          (i?'<label'+(custom?' hidden':'')+'>Focus<select aria-label="Specialty">'+opts(["Auto","Design","Engineering","Research","Quality","Strategy"],m.specialty)+'</select></label>':"")+
          '<button class="remove-member" aria-label="Remove member '+(i+1)+'">'+ico("trash-2")+'Remove</button></div>'+
        '<div class="row"><label>Connection<select aria-label="Connection '+(i+1)+'">'+available+'</select></label>'+
        '<label>Model<select class="model" aria-label="Model '+(i+1)+'"'+locked+'>'+opts(models,m.model)+(p.local||legacy?"":'<option value="">Custom ID…</option>')+'</select><input hidden autocomplete="off" placeholder="Enter model ID" aria-label="Custom model ID" required maxlength="120" value="'+esc(m.model)+'"></label>'+
        '<label>Effort<select aria-label="Effort '+(i+1)+'"'+locked+'>'+opts([...new Set([...levels(p,m.model),m.effort])],m.effort)+'</select></label>'+
        '</div><p class="fine member-status"></p></div>'
      function status(){
        const msg=displayIssue(m)
        const state=verified(p,m.model)?"Verified":p.state==="Verified"?"Untested model":p.state
        const assignment=role()
        const [icon,description]=teamRoles[assignment]||teamRoles.Auto
        const review=studioApp()&&i>4
        const fixed=custom&&(customRoles[i]||["Extra model","Remove this slot to continue","circle-alert"])
        row.querySelector(".member-role b").textContent=fixed?fixed[0]:review?"Advisor "+(i-4):assignment==="Auto"?"Specialist "+i:assignment
        row.querySelector(".member-role small").textContent=fixed?fixed[1]:review?["Design and usability","Data and behavior","Copy and audience","Errors and edge cases"][i-5]:description
        row.querySelector(".member-icon").innerHTML=ico(fixed?fixed[2]:icon)
        row.querySelector(".member-model b").textContent=m.model||"Choose a model"
        const connection=row.querySelector(".member-model small")
        connection.textContent=label(p)+(msg?" · Check setup":"")
        connection.classList.toggle("danger",!!msg)
        const note=row.querySelector(".member-status")
        note.textContent=label(p)+" · "+(msg||state)
        note.classList.toggle("danger",!!msg)
      }
      status()
      row.querySelector(".remove-member").onclick=()=>{
        members.splice(i,1);render()
        ;(list.children[Math.min(i,members.length-1)]?.querySelector("summary")||$("#add")).focus()
      }
      if(i)row.querySelector(".member-options select").onchange=e=>{m.specialty=e.target.value;hosted.checked=false;status();describe()}
      const [provider,model,effort]=row.querySelectorAll(".row select")
      provider.onchange=()=>{
        const target=profile(provider.value)
        const used=members.filter((v,n)=>n!==i&&v.provider===target.id).map(v=>v.model)
        const updated=member(target,m.specialty)
        if(used.includes(updated.model))updated.model=modelsOf(target).find(id=>!used.includes(id))||updated.model
        members[i]=updated
        render(i)
        list.children[i].querySelector(".row select").focus()
      }
      effort.onchange=()=>{m.effort=effort.value;hosted.checked=false;describe()}
      const field=row.querySelector("input")
      model.onchange=()=>{
        field.hidden=!!model.value
        if(!field.hidden){field.focus();field.select()}
        else {field.value=model.value;field.oninput()}
      }
      field.oninput=()=>{
        hosted.checked=false
        m.model=field.value.trim()
        const l=levels(p,m.model)
        if(!l.includes(m.effort))m.effort="default"
        effort.innerHTML=opts(l,m.effort)
        status()
        describe()
      }
      list.append(row)
    })
    if(!members.length)list.innerHTML='<p class="fine">Connect a model and add a lead to begin.</p>'
    $("#add").innerHTML=ico("plus")+(!members.length?"Add lead":custom&&members.length>=5?"Add advisor":"Add specialist")
    describe()
  }
  function pick(next){
    if(!next?.length){toast("No team is available. Test a connection first.");return}
    members=next
    cap.value=Math.max(cap.valueAsNumber||1,minimum())
    render()
  }
  if($("#autoTeam"))$("#autoTeam").onclick=()=>pick(suggested())
  if(manageable)$("#managed").onclick=()=>{
    const local=profile("ollama"),codex=profile("codex")
    const suggested=custom?local?.recommendations?.map(x=>x.model):local?.code_models
    const builders=codexLocalTeam(profiles,members[0],true)
    const team=custom&&builders.length?withLocalAdvisors(profiles,builders,true):builders
    if(!team?.length||!codex||!local){toast("Connect Codex and verify "+(custom?"six":"four")+" different local models first.");return}
    if(suggested?.length===team.length-1)for(const [i,model] of suggested.entries())team[i+1].model=model
    if(custom)$("#isolated").checked=true
    $("#backups").checked=$("#protected").checked=$("#skills").checked=true
    $("#managed").dataset.chosen=JSON.stringify(team.map(m=>[m.provider,m.model,m.specialty]))
    pick(team)
    $("#skills").dispatchEvent(new Event("change"))
  }
  $("#advisors").onclick=()=>pick(custom&&members.length===7?members.slice(0,5):withAdvisors())
  $("#codex-local").onclick=()=>{
    const next=localBuilders()
    if(!next.length){toast("Connect Codex and test four different Ollama models in Connections.");return}
    pick(next)
  }
  if($("#recommend"))$("#recommend").onclick=()=>{
    pick(recommended(questionText,mode))
  }
  $("#replace-local").onclick=()=>pick(replacements(members,profiles))
  list.parentElement.querySelector('[data-do="connections"]').onclick=e=>{
    e.stopPropagation()
    const offset=list.closest("section").scrollTop
    const pending=structuredClone(members)
    const pendingLimit=cap.value
    const pendingExpanded=[...list.children].findIndex(el=>el.open)
    const pendingAdvanced=$("#advanced").open
    returnToTeam=()=>{
      teamForm({members:pending,limit:pendingLimit,native:false,mode,modeName,text,brief,hasContext,save,expanded:pendingExpanded,advanced:pendingAdvanced})
      $("#members").closest("section").scrollTop=offset
    }
    connect()
  }
  $("#solo").onclick=()=>pick(members.slice(0,1))
  if($("#offline"))$("#offline").onclick=()=>pick(localTeam())
  $("#add").onclick=()=>{
    const options=choices(members.length)
    const allLocal=members.length&&members.every(row=>savedProfile(row.provider).local)
    const local=options.find(p=>p.id==="ollama")
    const fresh=options.find(p=>!members.some(m=>m.provider===p.id)&&p.state!=="Needs test")
    const hasFreeModel=p=>modelsOf(p).some(model=>!members.some(m=>m.provider===p.id&&m.model===model))
    const p=(!members.length&&options.find(p=>p.id==="codex"&&!localRequested))||(local&&hasFreeModel(local)&&local)||(!allLocal&&(fresh||options.find(hasFreeModel)))
    if(!p){toast("No unused models are available. Add a connection or test another model.");return}
    const m=member(p)
    const used=members.filter(row=>row.provider===p.id).map(row=>row.model)
    if(used.includes(m.model))m.model=modelsOf(p).find(n=>!used.includes(n))||m.model
    members.push(m)
    cap.value=Math.max(cap.valueAsNumber||1,minimum())
    render(members.length-1)
    list.lastChild.scrollIntoView({block:"nearest"})
  }
  cap.oninput=describe
  if(manageable)for(const key of ["protected","backups","isolated","skills","local-review"])$("#"+key)?.addEventListener("change",describe)
  if(approve)$("#reserve").onclick=()=>{cap.value=minimum()+2;describe();$("#apply").focus()}
  allow.onchange=describe
  hosted.onchange=describe
  $("#back").onclick=()=>{close();$("#prompt").focus()}
  $("#apply").onclick=protect(async()=>{
    const n=cap.valueAsNumber
    if(!Number.isInteger(n)||n<minimum()||n>18){
      $("#advanced").open=true;cap.focus()
      throw Error("Choose a limit from "+minimum()+" to 18.")
    }
    if(members.some(m=>!m.model))throw Error("Choose a model for each role.")
    if(structureIssue())throw Error(structureIssue())
    if(conflict()&&!hosted.checked)throw Error("Choose local models or allow online providers for this request.")
    const missing=members.find(displayIssue)
    if(approve&&missing)throw Error(displayIssue(missing))
    if(new Set(members.map(m=>JSON.stringify([m.provider,m.model,m.effort]))).size!==members.length)
      throw Error("Choose a different model or effort for each role.")
    const options={}
    if(custom)options.isolated_test=$("#isolated").checked
    if(guides)Object.assign(options,guides.options())
    if(manageable&&$("#protected").checked)options.protect_credits=true
    if(localReview())options.local_review=true
    if(approve&&!$("#backup-label").hidden&&$("#backups").checked)options.backups=true
    await save({members:structuredClone(members),limit:n,native:!coordinator()&&!$("#native-label").hidden&&allow.checked,...options},cap.disabled?Math.max(minimum(),Number(cap.dataset.previous)):n)
  })
  render(expanded)
}
