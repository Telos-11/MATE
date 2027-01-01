import {show, close, esc, ico} from "./team.js"

const first=["Who is this for, and what should they accomplish?","e.g. Visitors comparing work before booking a consultation"]
const style=["What should it look and feel like?","Style, colors, references, or things to avoid"]
const criteria=["How will you judge the result?","Your must-haves, constraints, and definition of done"]
const questions={
  build:[first,style,["Which pages and interactions matter most?","Content, navigation, calls to action and mobile behavior"],criteria],
  app:[first,["What should users be able to save and change?","Describe the data, actions and rules"],style,criteria],
  code:[["What should the program do?","Users, input, expected output and an example"],["What environment will run it?","Language, framework, runtime and dependencies"],["How should the parts fit together?","File structure, interfaces and data requirements"],criteria],
  revise:[["What should change?","Describe the specific parts to revise"],["What should stay exactly as it is?","Content, behavior, files or visual details to preserve"],criteria]
}
export const requestsCustomApp=text=>/\b(custom(?: (?:python|sqlite|and|server|web|local|full[ -]?stack))* (?:api|back[ -]?end|app|database|schema|server)|from scratch|template[ -]?free|(?:no|without|do not use|don't use|avoid) (?:(?:using|any|a|the|built-in|a built-in|predefined|pre-defined|premade|existing|provided|default) )*templates?)\b/i.test(text)

function backendChoice(custom){
  return '<fieldset class="backend-choice"><legend>How should MATE build it?</legend>'+
    '<label><input type="radio" id="app-records" name="backend" value="app" '+(custom?"":"checked")+'><span><b>Built-in records</b><small>Use MATE’s Python and SQLite server. Preview the app here.</small></span></label>'+
    '<label><input type="radio" id="app-custom" name="backend" value="custom" '+(custom?"checked":"")+'><span><b>Build from scratch</b><small>Four builders create the interface, Python backend and database. Test with Docker and download the source.</small></span></label>'+
    '</fieldset>'
}
function steps(mode,revision){
  if(revision)return "MATE will make a new version and preserve the current one."
  return ({
    code:"Your message is the brief. MATE can assign local models one file at a time, check the source and package the project.",
    custom:"MATE can split the work across four builders, then test the server, saved data and browser actions together.",
    app:"MATE can connect your interface to local records and test the main actions in a browser.",
    build:"MATE can divide the design, content and interactions between specialists, then check the page in a browser."
  })[mode]
}
export function interview(mode,previous,revision,custom,done){
  const qs=questions[revision?"revise":mode]
  const fields=qs.map(([title,hint],i)=>'<label class="brief-field"><span>'+esc(title)+'</span>'+
    '<textarea data-question="'+i+'" rows="2" maxlength="1200" placeholder="'+esc(hint)+'">'+esc(previous[title]||"")+'</textarea></label>')
  const count=mode==="app"||revision?2:1
  const expanded=qs.slice(count).some(([title])=>previous[title])
  const more='<details id="more-requirements" '+(expanded?'open':'')+'><summary>'+ico("settings-2")+(mode==="code"&&!revision?"Environment and requirements":"More requirements")+' · optional'+ico("chevron-down")+'</summary>'+fields.slice(count).join("")+'</details>'
  const choice=mode==="app"&&!revision?backendChoice(custom):""
  const intro='<div class="brief-plan">'+ico("workflow")+'<div><b>How MATE can help</b><p aria-live="polite" id="brief-plan">'+steps(choice&&custom?"custom":mode,revision)+'</p></div></div>'
  show(revision?"Request changes":"Project brief",choice+intro+'<p class="fine">Skip any questions your message already covers.</p>'+fields.slice(0,count).join("")+more,
    '<p class="fine brief-status">Nothing is sent until you approve the team.</p><button id="brief-cancel">Back</button><button id="brief-review" class="primary">Review team'+ico("arrow-right")+'</button>',"brief-dialog")
  const body=document.querySelector("#dialog-inner")
  const inputs=[...body.querySelectorAll("[data-question]")]
  body.querySelectorAll('input[name="backend"]').forEach(el=>el.onchange=()=>{body.querySelector("#brief-plan").textContent=steps(el.value,false)})
  const answers=()=>Object.fromEntries(inputs.map((input,i)=>[qs[i][0],input.value.trim()]).filter(([,answer])=>answer))
  body.querySelector("#brief-cancel").onclick=()=>{close();document.querySelector("#prompt").focus()}
  body.querySelector("#brief-review").onclick=()=>done(answers(),body.querySelector('input[name="backend"]:checked')?.value||mode)
  const focus=body.querySelector('input[name="backend"]:checked')||inputs[0]
  focus.focus({preventScroll:true})
  body.querySelector("section").scrollTop=0
}
