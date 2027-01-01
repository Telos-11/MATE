// Only the reviewed note travels with the request. Keep file contents in this dialog.
import {api,show,esc,ico,toast} from "./team.js"
const $=s=>document.querySelector(s)
const title=s=>s.replace(/^mate-/,"").split("-").map(w=>w[0].toUpperCase()+w.slice(1)).join(" ")
const download=(field,label)=>'<a class="btn secondary" href="/api/skills/download/'+field+'" download>'+ico("download")+label+'</a>'
let guideList
async function guides(){
  if(!guideList)guideList=await api("/skills")
  return guideList
}
function body(text){
  return text.replace(/^\uFEFF/,"").replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/,"").trim()
}
function summary(text){
  return body(text).split(/\n\s*\n/).find(x=>!x.startsWith("#")&&!x.startsWith("~~~")&&x.length>40)?.slice(0,600)||body(text).slice(0,600)
}
export async function library(){
  const all=await guides()
  const links=download("all","All "+all.length)+download("frontend","Frontend")+download("engineering","Other fields")
  show("Skills",'<p class="fine">MATE gives each role a short guide. Add a guide from this library or a SKILL.md file when you review a request. Skills use existing calls.</p>'+
    '<div class="pack-links">'+links+'</div><div class="skill-filter"><input id="skill-find" type="search" aria-label="Search skills" placeholder="Search skills or publishers"><select id="skill-field" aria-label="Field"><option value="">All fields</option>'+
    [...new Set(all.map(s=>s.category))].map(f=>'<option>'+esc(f)+'</option>').join("")+'</select></div><div id="guide-list"></div>'+
    '<p class="fine">Text editions include licenses and available Markdown references. Optional scripts, tools and assets are excluded.</p>',"","skill-dialog")
  const filter=()=>{
    const query=$("#skill-find").value.toLowerCase().trim(),field=$("#skill-field").value
    const rows=all.filter(x=>(!field||field===x.category)&&(title(x.name)+" "+x.name+" "+x.source).toLowerCase().includes(query))
    $("#guide-list").innerHTML=rows.map(x=>'<details><summary><b>'+esc(title(x.name))+'</b><small>'+esc(x.source)+' · '+esc(x.category)+'</small></summary><pre>'+esc(body(x.text))+'</pre></details>').join("")||'<p class="fine">No matching skills.</p>'
  }
  filter()
  $("#skill-find").oninput=filter
  $("#skill-field").onchange=filter
}
export function skillOptions(auto){
  return '<details id="skill-options"><summary>'+ico("book-open")+'Skills <span id="guide-state">'+(auto?"Automatic":"Optional")+'</span></summary>'+
    (auto?'<label class="check"><input id="skills" type="checkbox" checked><span>Match MATE guides to each assignment</span></label>':"")+
    '<p class="fine">Choose an extra guide or import a Codex, Claude or other SKILL.md file. Only the reviewed excerpt goes to the selected role and any approved backup. It may appear in drafts shared online. No extra AI call.</p>'+
    '<label>Guide<select id="skill-guide"><option value="">None</option></select></label>'+
    '<label class="skill-import">Import SKILL.md<input type="file" id="skill-upload" accept=".md"></label>'+
    '<div id="skill-edit" hidden><label>Send to<select id="skill-who"></select></label>'+
    '<details><summary>Read full guide</summary><pre id="skill-full"></pre></details>'+
    '<label>Excerpt to send · edit before approval<textarea id="skill-note" rows="5" maxlength="600"></textarea></label>'+
    '<p class="fine">Up to 600 characters. Keep private information out. Scripts are never imported.</p></div></details>'
}
function parseFile(raw){
  const text=raw.replace(/^\uFEFF/,"").replace(/\r\n/g,"\n")
  const head=text.match(/^---\n([\s\S]*?)\n---\n/)?.[1]
  const name=head?.match(/^name:\s*["']?([a-z0-9]+(?:-[a-z0-9]+)*)["']?[ \t]*$/m)?.[1]
  if(!name||name.length>64||!/^description:[ \t]*\S/m.test(head)||!body(text)||/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/.test(text))throw Error("Choose a text SKILL.md with a name, description and instructions.")
  return {name,text}
}
export function mountSkills(){
  const root=$("#skill-options"),guide=$("#skill-guide"),upload=$("#skill-upload"),who=$("#skill-who")
  const items=new Map()
  let pending=0,loaded=false
  function state(){
    $("#guide-state").textContent=guide.value?title(items.get(guide.value).name):$("#skills")?.checked?"Automatic":"Optional"
  }
  root.ontoggle=async()=>{
    if(loaded||!root.open)return
    loaded=true
    try{
      const catalog=await guides()
      if(!root.isConnected)return
      for(const entry of catalog){
        items.set(entry.name,entry)
        guide.add(new Option(title(entry.name)+" · "+entry.source,entry.name))
      }
    }catch(err){loaded=false;toast(err.message)}
  }
  function select(){
    const item=items.get(guide.value)
    $("#skill-edit").hidden=!item
    $("#skill-full").textContent=item?body(item.text):""
    $("#skill-note").value=item?summary(item.text):""
    state()
  }
  guide.onchange=()=>{pending++;upload.value="";select()}
  if($("#skills"))$("#skills").onchange=state
  upload.onchange=async()=>{
    const file=upload.files[0],ticket=++pending
    if(!file)return
    guide.value="";select()
    try{
      if(!/\.md$/i.test(file.name)||file.size>65536)throw Error("Choose a Markdown guide up to 64 KB.")
      const data=parseFile(new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer()))
      if(!root.isConnected||ticket!==pending)return
      guide.querySelector('[value="_import"]')?.remove()
      items.set("_import",data)
      guide.add(new Option(title(data.name)+" · Imported","_import"))
      guide.value="_import";select()
    }catch(err){if(root.isConnected&&ticket===pending){upload.value="";toast(err.message)}}
  }
  return {
    describe(direct,labels){
      root.hidden=direct
      const old=who.value
      who.replaceChildren(...labels.map((label,i)=>new Option(label,String(i))))
      who.value=old&&Number(old)<labels.length?old:String(labels.length>1?1:0)
    },
    options(){
      if(root.hidden)return {}
      const result=$("#skills")?.checked?{skill_pack:true}:{}
      if(guide.value){
        const text=$("#skill-note").value.trim()
        if(!text)throw Error("Enter an excerpt or choose None under Skills.")
        result.skill_note={name:items.get(guide.value).name,slot:Number(who.value),text}
      }
      return result
    }
  }
}
