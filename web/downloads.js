const catalog=[
  ["qwen2.5-coder:7b","Qwen 2.5 Coder 7B","Code & debugging","4.7 GB"],
  ["gemma3:4b","Gemma 3 4B","Writing & review","3.4 GB"],
  ["qwen3:4b","Qwen 3 4B","Planning & reasoning","2.5 GB"],
  ["deepseek-r1:1.5b","DeepSeek R1 1.5B","Distilled reasoning model","1.1 GB"],
  ["llama3.2:3b","Llama 3.2 3B","Meta · Chat & writing","2.0 GB"],
  ["glm4:9b","GLM-4 9B","Zhipu AI · May also use system RAM","5.5 GB"],
  ["phi4-mini:3.8b","Phi-4 Mini 3.8B","Microsoft · Reasoning & code","2.5 GB"],
  ["qwen3.5:9b","Qwen 3.5 9B","Engineering · Uses system RAM","6.6 GB"],
  ["deepseek-r1:8b","DeepSeek R1 8B","Distilled reasoning & QA","5.2 GB"],
  ["granite-code:8b","Granite Code 8B","IBM · Implementation & review","4.6 GB"],
  ["gemma4:e2b","Gemma 4 E2B","Google · Design critique & writing","4.6 GB"],
  ["ministral-3:8b","Ministral 3 8B","Multilingual copy · May use system RAM","6.0 GB"],
  ["qwen3:8b","Qwen 3 8B","Analysis & requirements","5.2 GB"],
  ["qwen3-vl:4b","Qwen 3 VL 4B","Layout & content","3.3 GB"],
  ["codegemma:7b","CodeGemma 7B","Google · Code & tests","5.0 GB"]
]
const active=state=>state==="downloading"||state==="queued"
const bytes=n=>n>=1e9?(n/1e9).toFixed(2)+" GB":n>=1e6?(n/1e6).toFixed(1)+" MB":n>=1000?Math.round(n/1000)+" KB":n+" B"
const icon=id=>'<svg class="ico" aria-hidden="true"><use href="/assets/icons.svg#'+id+'"/></svg>'

export function localDownloads({show,api,load,connect,esc,toast}){
  show("Local models",
    '<div id="downloads"><p class="fine">Run these models on your computer with Ollama. Interrupted downloads resume when you reopen MATE.</p>'+
    '<div class="download-status" role="status">Checking local models…</div><button class="secondary" id="download-refresh" hidden>Retry</button>'+
    '<div id="download-list"></div><div id="download-other" hidden></div></div>',
    '<button id="download-back">'+icon("arrow-left")+'Connections</button>',"downloads-dialog")
  const panel=document.querySelector("#downloads"),list=panel.querySelector("#download-list")
  const notice=panel.querySelector(".download-status"),retry=panel.querySelector("#download-refresh")
  const current=()=>panel.isConnected&&panel.closest("dialog")?.open
  const rows=new Map(),pending=new Set()
  let timer,version=0
  document.querySelector("#download-back").onclick=connect
  retry.onclick=()=>refresh()
  function render([name,title,use,size],model){
    let row=rows.get(name)
    if(!row){
      row=document.createElement("div")
      row.className="line download-model"
      row.innerHTML='<div><b>'+esc(title)+'</b><small>'+esc(use)+' · '+esc(size)+'</small></div>'+
        '<button class="secondary"></button><div class="download-info" hidden><progress max="100" aria-label="'+esc(title)+' download"></progress><small></small></div>'
      row.querySelector("button").onclick=()=>change(name,row)
      rows.set(name,row)
      list.append(row)
    }
    const {state,message}=model,button=row.querySelector("button"),info=row.querySelector(".download-info")
    const bar=info.querySelector("progress"),text=info.querySelector("small")
    const busy=active(state),done=state==="installed"
    if(row.dataset.state!==state||row.dataset.health!==(model.health||"")){
      row.dataset.health=model.health||""
      if(done&&row.dataset.state&&model.health==="verified")toast(title+" passed its local test.")
      if(done&&model.health==="failed")toast(title+" failed its test. Retest it in Connections.")
      row.dataset.state=state
      const label=done?({verified:"Verified",checking:"Testing…",failed:"Unavailable"}[model.health]||"Installed"):busy?"Cancel":state==="failed"?"Retry":"Download"
      button.innerHTML=(done?icon("circle-check"):busy?"":icon("download"))+label
      button.setAttribute("aria-label",label+" "+title)
      button.tabIndex=done?-1:0
      info.hidden=!busy&&state!=="failed"
      bar.hidden=state!=="downloading"
    }
    button.setAttribute("aria-disabled",String(done||pending.has(name)))
    if(state==="downloading"){
      const total=Math.max(0,Number(model.total)||0),received=Math.max(0,Number(model.completed)||0)
      if(total){
        const percent=Math.min(100,Math.floor(received*100/total))
        bar.value=percent
        text.textContent=bytes(received)+" of "+bytes(total)+" · "+percent+"%"+(message?.includes("Retrying")?" · "+message:"")
      }else{
        bar.removeAttribute("value")
        text.textContent=received?bytes(received)+" downloaded":message||"Starting download…"
      }
    }else if(state==="queued")text.textContent="Queued"
    else if(state==="failed")text.textContent=message||"Download failed. Check your connection and retry."
  }
  async function refresh(){
    if(!current())return
    clearTimeout(timer)
    const id=++version
    try{
      const {models}=await api("/downloads")
      if(!current()||id!==version)return
      let downloading=false,changed=false
      for(const entry of catalog){
        const model=models.find(x=>x.name===entry[0])
        if(!model)continue
        const prior=rows.get(model.name)?.dataset.state
        if(prior&&model.state==="installed"&&(prior!=="installed"||rows.get(model.name)?.dataset.health!==(model.health||"")))changed=true
        render(entry,model)
        downloading ||= active(model.state)||model.health==="checking"
      }
      if(document.activeElement===retry)document.querySelector("#download-back").focus()
      retry.hidden=true
      notice.hidden=true
      if(downloading)timer=setTimeout(refresh,1300)
      if(changed)load().catch(e=>{if(current())toast(e.message)})
    }catch(e){
      if(!current()||id!==version)return
      notice.textContent=e.message
      notice.hidden=retry.hidden=false
    }
  }
  async function change(name,row){
    if(pending.has(name)||row.dataset.state==="installed")return
    pending.add(name)
    const button=row.querySelector("button")
    button.setAttribute("aria-disabled","true")
    try{
      const suffix=active(row.dataset.state)?"/cancel":""
      await api("/downloads/"+encodeURIComponent(name)+suffix,"POST",{})
    }catch(e){if(current())toast(e.message)}
    finally{
      pending.delete(name)
      await refresh()
      if(current())button.setAttribute("aria-disabled",String(row.dataset.state==="installed"))
    }
  }
  refresh()
  api("/providers").then(({providers})=>{
    if(!current())return
    const extras=providers.find(p=>p.id==="ollama")?.models.filter(name=>!catalog.some(m=>m[0]===name))
    if(!extras?.length)return
    const other=panel.querySelector("#download-other")
    other.innerHTML='<h3>Also installed</h3><p class="fine">'+extras.map(esc).join(" · ")+"</p>"
    other.hidden=false
  }).catch(e=>{if(current())toast(e.message)})
}
