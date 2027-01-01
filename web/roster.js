// Model names guide suggestions only. The user picks the team before any work runs.
const legacy={claude_local:"Claude Code",copilot_local:"Copilot CLI"}
export const isLegacy=id=>Object.hasOwn(legacy,id)
export function label(p){
  if(isLegacy(p.id))return "Ollama via "+legacy[p.id]+" (legacy)"
  if(p.id==="ollama")return "Ollama • local"
  if(p.id==="claude")return "Claude Code • hosted"
  if(p.id==="copilot")return "GitHub Copilot • hosted"
  return p.label
}
export function levels(p,model){
  return Object.hasOwn(p.levels||{},model)?p.levels[model]:p.efforts
}
export const verified=(p,id)=>p?.verified_models?.includes(id)===true
const blocked=(p,id)=>p?.unavailable_models?.includes(id)===true
export const modelsOf=p=>p?.models.filter(id=>!blocked(p,id))||[]
export const cooling=p=>(p?.retry_at||0)>Date.now()/1000
export const usable=p=>p?.usable&&!isLegacy(p.id)&&!cooling(p)&&modelsOf(p).length>0
const ready=p=>usable(p)&&p.state!=="Needs test"

export function issue(p,model){
  if(isLegacy(p.id))return "Legacy client. Choose Ollama or another connection."
  if(!p.usable)return p.state+". Open Connections or choose another provider."
  if(cooling(p))return "Rate limited. Retry after "+new Date(p.retry_at*1000).toLocaleTimeString()+"."
  if(blocked(p,model))return "This model failed its test. Retest or replace it."
  if(p.local&&!p.models.includes(model))return "Model missing. Download it or choose another."
  if(p.state==="Needs test"&&!verified(p,model))return "Test this connection first."
  return ""
}

// Prefer models that have actually replied. Within that pool, prioritize model
// families by task and use size only as a tie-breaker inside the same family.
const families={
  Engineering:[/qwen.*coder/,/granite.*code/,/codegemma/,/qwen3\.5/,/coder|codestral/,/glm/],
  Design:[/qwen.*vl/,/gemma4/,/gemma3/,/ministral/,/qwen3\.5/],
  Quality:[/deepseek-r1/,/qwen3\.5/,/qwen3/,/phi4/,/glm/],
  Research:[/qwen3\.5/,/glm/,/deepseek/,/qwen3/,/ministral/],
  Strategy:[/ministral/,/qwen3\.5/,/glm/,/phi4/,/gemma/]
}
function rank(model,role){
  const name=model.toLowerCase(),list=families[role]||families.Engineering
  const i=list.findIndex(re=>re.test(name))
  const size=Number(name.match(/(\d+(?:\.\d+)?)b\b/)?.[1]||0)
  return (i<0?list.length:i)+(size>0&&size<2?list.length+1:0)-Math.min(size,12)/20
}
function pickModel(p,role,used=new Set(),verifiedOnly=false){
  let choices=modelsOf(p).filter(id=>!used.has(id))
  const tested=choices.filter(id=>verified(p,id))
  if(verifiedOnly||tested.length)choices=tested
  if(p.local)return choices.sort((a,b)=>rank(a,role)-rank(b,role))[0]
  const preferred={codex:"gpt-6.2-astra",agy:"gemini-4-hydrogen-low"}[p.id]
  return choices.includes(preferred)?preferred:choices[0]
}
export function member(p,specialty="Auto",model=pickModel(p,specialty)){
  return {provider:p.id,model,specialty,effort:p.id==="codex"&&levels(p,model).includes("medium")?"medium":"default"}
}

// The one online member is explicit. Never substitute a second hosted model.
export function codexLocalTeam(profiles,lead,custom=false){
  const codex=profiles.find(p=>p.id==="codex"&&ready(p))
  const local=profiles.find(p=>p.id==="ollama"&&ready(p))
  if(!codex||!local)return []
  const team=[lead?.provider==="codex"&&modelsOf(codex).includes(lead.model)?{...lead}:member(codex)]
  const used=new Set()
  const jobs=custom
    ?[["Engineering","ministral-3:8b"],["Design","qwen3.5:9b"],["Engineering","qwen2.5-coder:7b"],["Engineering","qwen3:4b"]]
    :[["Engineering","qwen2.5-coder:7b"],["Design","gemma3:4b"],["Strategy","qwen3.5:9b"],["Quality","qwen3:4b"]]
  for(const [focus,preferred] of jobs){
    const keep=verified(local,preferred)&&modelsOf(local).includes(preferred)&&!used.has(preferred)
    const id=keep?preferred:pickModel(local,focus,used,true)
    if(!id)return []
    used.add(id)
    team.push(member(local,focus,id))
  }
  return team
}
export function withLocalAdvisors(profiles,team,custom=false){
  const local=profiles.find(p=>p.id==="ollama"&&ready(p))
  if(!local||team[0]?.provider!=="codex"||team.length!==5)return null
  const used=new Set(team.filter(m=>m.provider==="ollama").map(m=>m.model))
  const next=[...team]
  const slots=custom?[["Quality","qwen3:8b"],["Design","gemma3:4b"]]:[["Design"],["Quality"]]
  for(const [focus,preferred] of slots){
    const keep=preferred&&verified(local,preferred)&&modelsOf(local).includes(preferred)&&!used.has(preferred)
    const id=keep?preferred:pickModel(local,focus,used,true)
    if(!id)return null
    used.add(id)
    next.push(member(local,focus,id))
  }
  return next
}
export const requestsLocalOnly=text=>/\b(?:(?:local|offline)[\s-]+only|only local (?:models?|llms?|ai)|no (?:cloud|online models?|hosted models?))\b/i.test(text)
export function suggestTeam(profiles,text="",mode="auto",offline=false){
  const team=[],pool=profiles.filter(ready)
  const localOnly=offline||requestsLocalOnly(text)
  function assign(role,order){
    for(const id of localOnly?["ollama"]:order){
      const p=pool.find(p=>p.id===id)
      if(!p)continue
      const used=team.filter(m=>m.provider===id)
      if(!p.local&&used.length)continue
      const model=pickModel(p,role,new Set(used.map(m=>m.model)))
      if(model){team.push(member(p,role,model));return}
    }
  }
  if(!localOnly)assign("Auto",["codex"])
  const engineering=/\bphp\b/i.test(text)?["agy","ollama","claude","copilot"]:["claude","copilot","ollama","agy"]
  const design=["agy","gemini","ollama","claude"]
  const visual=mode==="build"||/\b(design|aesthetic|frontend|visual|interface|layout|css)\b/i.test(text)
  const research=mode==="ask"||/\b(research|compare|investigate)\b/i.test(text)
  const work=research?["Research","Strategy"]:visual?["Design","Engineering"]:["Engineering","Design"]
  if(offline||(!text&&mode==="auto")){
    if(offline)assign("Engineering",["ollama"])
    else assign("Design",design)
    assign("Quality",["ollama","copilot","claude","agy"])
    if(offline)assign("Design",["ollama"])
  }else{
    work.push("Quality")
    if(mode==="app")work.push("Strategy")
    for(const role of work){
      const order={Design:design,Engineering:engineering,Quality:["ollama","copilot","claude"],
        Research:["gemini","deepseek","ollama","agy"],Strategy:["ollama","zai","anthropic"]}[role]
      assign(role,order)
    }
  }
  if(!localOnly&&(!team.length||(team.length===1&&team[0].provider==="codex"))){
    assign("Engineering",pool.map(p=>p.id).filter(id=>id!=="codex"))
  }
  if(team.length===1&&team[0].provider==="codex")return []
  if(team.length)team[0].specialty="Auto"
  return team
}

// Only migrate on explicit request. Keep surviving slots, require a distinct
// tested model for each replacement, and leave the draft intact if short.
export function replacements(members,profiles){
  const local=profiles.find(p=>p.id==="ollama")
  if(!usable(local))return null
  const needs=members.map(m=>{
    const p=profiles.find(p=>p.id===m.provider)
    return !p||!!issue(p,m.model)
  })
  if(!needs.some(Boolean))return null
  const used=new Set(members.filter((m,i)=>!needs[i]&&m.provider==="ollama").map(m=>m.model))
  const next=[...members]
  for(const [i,m] of members.entries()){
    if(!needs[i])continue
    const keep=verified(local,m.model)&&modelsOf(local).includes(m.model)&&!used.has(m.model)
    const model=keep?m.model:pickModel(local,m.specialty,used,true)
    if(!model)return null
    used.add(model)
    next[i]=member(local,m.specialty,model)
  }
  return next
}
