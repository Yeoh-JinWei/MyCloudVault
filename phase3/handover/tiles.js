"use strict";
// Render in the signed-in tab from the existing version-specific preview endpoint.
// No permanent thumbnail store, tracking identifiers, or third-party URLs.
(() => {
  const queue=[];
  let running=0;
  function listen(el,kind,signal) {
    return new Promise((resolve,reject)=>{
      const finish=e=>{
        el.removeEventListener(kind,finish);
        el.removeEventListener("error",finish);
        signal.removeEventListener("abort",finish);
        if(e.type===kind) resolve(); else reject(Error("Media unavailable"));
      };
      signal.throwIfAborted();
      el.addEventListener(kind,finish);
      el.addEventListener("error",finish);
      signal.addEventListener("abort",finish);
    });
  }
  async function media(data,kind,ctx,signal) {
    const video=kind==="video",el=document.createElement(video?"video":"audio");
    const url=URL.createObjectURL(data);
    try{
      el.preload=video?"auto":"metadata"; el.muted=true; el.playsInline=true;
      const ready=listen(el,video?"loadeddata":"loadedmetadata",signal);
      el.src=url;
      await ready;
      if(!Number.isFinite(el.duration)||el.duration<=0) throw Error();
      if(video){
        if(!el.videoWidth||!el.videoHeight) throw Error();
        if(el.duration>.25) {
          const seek=listen(el,"seeked",signal);
          el.currentTime=Math.min(el.duration*.25,1.5);
          await seek;
        }
        const size=Math.min(el.videoWidth,el.videoHeight);
        ctx.drawImage(el,(el.videoWidth-size)/2,(el.videoHeight-size)/2,size,size,0,0,144,144);
      } else {
        if(el.duration>300) throw Error("Long recording");
        const engine=new OfflineAudioContext(1,1,8000);
        const decoded=await engine.decodeAudioData(await data.arrayBuffer());
        const samples=decoded.getChannelData(0);
        ctx.fillStyle="#efeaff";ctx.fillRect(0,0,144,144);ctx.fillStyle="#6643be";
        for(let i=0;i<22;i++){
          let peak=0;
          for(let k=Math.floor(samples.length*i/22); k<Math.floor(samples.length*(i+1)/22);k+=4)
            peak=Math.max(peak,Math.abs(samples[k]));
          const h=Math.max(3,Math.min(92,Math.sqrt(peak)*96));
          ctx.fillRect(7+6*i,66-h/2,4,h);
        }
      }
    } finally {
      el.removeAttribute("src"); el.load(); URL.revokeObjectURL(url);
    }
  }
  async function firstPage(data,ctx,signal) {
    const pdf=await import("/static/pdfjs.js");
    pdf.GlobalWorkerOptions.workerSrc="/static/pdfworker.js";
    signal.throwIfAborted();
    const task=pdf.getDocument({data:new Uint8Array(data),isEvalSupported:false,
      useWasm:false,maxImageSize:16000000,disableFontFace:true,useSystemFonts:true,
      enableXfa:false,stopAtErrors:true});
    const stop=()=>{task.destroy().catch(()=>{});};
    signal.addEventListener("abort",stop,{once:true});
    try{
      const doc=await task.promise;
      const page=await doc.getPage(1), box=page.getViewport({scale:1});
      const scale=Math.min(144/box.width,144/box.height);
      const viewport=page.getViewport({scale});
      await page.render({canvasContext:ctx,viewport,transform:[1,0,0,1,(144-viewport.width)/2,0],
        annotationMode:pdf.AnnotationMode.DISABLE}).promise;
    } finally {
      signal.removeEventListener("abort",stop);
      if(!signal.aborted) await task.destroy();
    }
  }
  function excerpt(value,ctx,ext) {
    if(!value || value.startsWith("No text excerpt available.")) throw Error();
    const sheet=["csv","xlsx","ods","tsv"].includes(ext);
    const slide=["pptx","odp"].includes(ext);
    const colour=sheet?"#258464":slide?"#bf5127":"#4064ae";
    ctx.fillStyle="#fafbff";ctx.fillRect(0,0,144,144);
    ctx.fillStyle=colour;ctx.fillRect(9,10,126,7);
    ctx.fillStyle="#35415d";ctx.textBaseline="top";ctx.font="13px sans-serif";
    let y=23;
    for(const line of value.slice(0,220).split(/\r?\n/)){
      const chunks=Array.from(line.trim()||" ");
      while(chunks.length && y<=108) {
        ctx.fillText(chunks.splice(0,16).join(""),10,y,124);
        y+=17;
      }
      if(y>108) break;
    }
  }
  async function render(row) {
    const tile=row.querySelector(".file"), d=row.dataset;
    if(!tile||!row.isConnected) return;
    const canvas=document.createElement("canvas");
    canvas.width=canvas.height=144; canvas.setAttribute("aria-hidden","true");
    const ctx=canvas.getContext("2d");
    const signal=AbortSignal.timeout(15000);
    const res=await fetch("/files/"+d.doc+"/"+d.version+(d.kind==="office"?"/thumbnail":"/preview"),{cache:"no-store",redirect:"error",signal});
    if(!res.ok) throw Error();
    if(d.kind==="office" && res.headers.get("Content-Type")?.startsWith("image/png")){
      const cover=await createImageBitmap(await res.blob());
      const scale=Math.min(144/cover.width,144/cover.height);
      ctx.drawImage(cover,(144-cover.width*scale)/2,0,cover.width*scale,cover.height*scale);
      cover.close();
    } else if(d.kind==="pdf") await firstPage(await res.arrayBuffer(),ctx,signal);
    else if(d.kind==="video"||d.kind==="audio") await media(await res.blob(),d.kind,ctx,signal);
    else excerpt((await res.json()).text,ctx,d.filename.split(".").pop().toLowerCase());
    signal.throwIfAborted();
    tile.prepend(canvas);
    tile.classList.add("has-tile");
    tile.dataset.rendered=d.kind;
  }
  function next() {
    while(running<2 && queue.length){
      const row=queue.shift();running++;
      render(row).catch(()=>{row.dataset.thumbnail="fallback";}).finally(()=>{running--;next();});
    }
  }
  const observer=new IntersectionObserver(entries=>{
    for(const entry of entries){
      if(!entry.isIntersecting) continue;
      observer.unobserve(entry.target);
      queue.push(entry.target);
    }
    next();
  });
  for(const row of document.querySelectorAll(".entry[data-kind]")){
    if(!row.dataset.kind||row.dataset.kind==="image")continue;
    if(navigator.connection?.saveData && ["video","audio","pdf"].includes(row.dataset.kind))continue;
    observer.observe(row);
  }
})();
