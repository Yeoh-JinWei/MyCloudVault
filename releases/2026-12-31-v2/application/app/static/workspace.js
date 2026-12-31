"use strict";
(() => {
  for (const el of document.querySelectorAll("[data-excerpt]")) {
    fetch(el.dataset.excerpt).then(response => {
      if (!response.ok) throw Error();
      return response.json();
    }).then(data => {el.textContent = data.text;})
      .catch(() => {el.textContent = "Excerpt unavailable. Refresh or download the original.";});
  }
  function focusUpload() {
    const upload = document.querySelector("#version-upload");
    if (upload && location.hash === "#version-upload") {
      upload.open = true;
      upload.scrollIntoView({block: "center"});
      upload.querySelector("input[type=file]").focus({preventScroll:true});
    }
  }
  focusUpload();
  window.addEventListener("hashchange", focusUpload);
  const form=document.querySelector("form.upload");
  if(!form)return;
  const input=form.querySelector("#file"), panel=form.closest("#new");
  const output=form.querySelector(".upload-status"), submit=form.querySelector("button.primary");
  const indicator=form.querySelector(".upload-meter"), meter=form.querySelector("progress");
  const note=form.querySelector(".progress-note"), target=form.querySelector(".upload-target");
  let busy=false, destination=input.dataset.folder||"", dropped=false;
  function loading(on){
    busy=on; submit.disabled=on;
    indicator.hidden=!on;
    form.setAttribute("aria-busy",String(on));
    if(panel){
      panel.querySelector(".close").disabled=on;
      if(on&& !panel.matches(":popover-open"))panel.showPopover();
    }
    if(!on)meter.removeAttribute("value");
  }
  function status(label,percent=null){
    note.textContent=label;
    if(percent===null)meter.removeAttribute("value");
    else meter.value=percent;
  }
  const issues=form.querySelector("#file-issues");
  const supported=new Set(input.accept.toLowerCase().split(",").map(s=>s.trim()));
  function issue(file){
    const name=file.name.normalize("NFC"), ext=name.slice(name.lastIndexOf(".")).toLowerCase();
    const max=ext===".json"?2:10;
    if(!file.size)return "This file is empty. Save some content before uploading.";
    if(file.size>max*1048576){
      const amount=file.size<=max*1048576+10485?"just over "+max:(file.size/1048576).toFixed(2);
      return "This file is "+amount+" MiB. The limit is "+max+" MiB"+(max===2?" for JSON":"")+". "+(max===2?"Split the data into smaller files.":"Compress it or export a smaller copy.");
    }
    if(!name.trim()||name.startsWith(".")||name.includes("..")||/[\\/:\p{C}]/u.test(name))
      return "Rename this file without leading dots, double dots, slashes, colons or hidden characters.";
    if(new TextEncoder().encode(name).length>150)return "Shorten the filename to 150 UTF-8 bytes or fewer.";
    if(!name.includes(".")||!supported.has(ext))return "Unsupported file type. Export it in one of the supported formats listed above.";
    return "";
  }
  function clearIssues(){
    issues.hidden=true;issues.replaceChildren();input.removeAttribute("aria-invalid");
  }
  function warn(title,lines,action,fn){
    clearIssues();
    const strong=document.createElement("strong");strong.textContent=title;issues.append(strong);
    for(const line of lines){
      const p=document.createElement("p");p.textContent=line;issues.append(p);
    }
    if(action){
      const button=document.createElement("button");button.type="button";button.className="link";
      button.textContent=action;button.addEventListener("click",fn);issues.append(button);
    }
    issues.hidden=false;
  }
  function choose(){
    input.value="";clearIssues();output.textContent="";submit.disabled=false;input.focus();input.click();
  }
  function selected(){
    clearIssues();output.textContent="";submit.disabled=false;
    const files=Array.from(input.files);
    const limit=panel?8:1;
    if(files.length>limit){
      warn("Too many files",["You selected "+files.length+". Choose up to "+limit+" at a time. Nothing has been uploaded."],"Choose files again",choose);
    }else{
      const good=[],problems=[];
      for(const file of files){
        const reason=issue(file);
        if(reason)problems.push(file.name+" — "+reason);else good.push(file);
      }
      if(!problems.length){output.textContent=files.map(f=>f.name).join("\n");return true;}
      const title=files.length===1?(problems[0].includes("The limit is")?"File too large":"Check this file before uploading"):problems.length+" of "+files.length+" files need attention";
      warn(title,problems,good.length?"Keep "+good.length+" valid file"+(good.length===1?"":"s"):"Choose another file",good.length?()=>{
        const rest=new DataTransfer();for(const f of good)rest.items.add(f);
        input.files=rest.files;selected();submit.focus();
      }:choose);
      output.textContent=good.length?"Ready · "+good.map(f=>f.name).join(", ")+"\nNothing has been uploaded.":"Nothing has been uploaded.";
    }
    input.setAttribute("aria-invalid","true");submit.disabled=true;
    return false;
  }
  input.addEventListener("change",selected);
  window.addEventListener("pageshow",e=>{
    if(e.persisted){loading(false);input.disabled=false;form.reset();selected();if(panel && panel.matches(":popover-open"))panel.hidePopover();}
  });
  if(panel){
    function resetTarget(){
      destination=input.dataset.folder||"";
      dropped=false;target.textContent="Folder · "+target.dataset.current;
    }
    panel.addEventListener("toggle",e=>{
      if(e.newState==="closed"&&!busy){
        form.reset();selected();
        resetTarget();
      } else if(e.newState==="closed"&&busy && document.visibilityState==="visible") {
        panel.showPopover();
      }
    });
    function clearDrop(){
      document.body.classList.remove("dropping");
      document.querySelectorAll(".drop-here").forEach(el=>el.classList.remove("drop-here"));
    }
    window.addEventListener("dragover",e=>{
      if(!e.dataTransfer.types.includes("Files"))return;
      e.preventDefault();
      if(busy || document.querySelector("dialog[open]")){e.dataTransfer.dropEffect="none";return;}
      clearDrop();
      const folder=e.target.closest("[data-drop]");
      if(folder) folder.classList.add("drop-here");
      else document.body.classList.add("dropping");
      e.dataTransfer.dropEffect="copy";
    });
    window.addEventListener("dragleave",e=>{if(!e.relatedTarget && e.dataTransfer.types.includes("Files"))clearDrop();});
    window.addEventListener("drop",e=>{
      if(!e.dataTransfer.types.includes("Files"))return;
      clearDrop();e.preventDefault();
      if(busy || document.querySelector("dialog[open]"))return;
      const folder=e.target.closest("[data-drop]");
      if(!panel.matches(":popover-open"))panel.showPopover();
      resetTarget();form.reset();selected();
      if(!e.dataTransfer.files.length||[...e.dataTransfer.items].some(item=>item.webkitGetAsEntry?.()?.isDirectory)){
        warn("Choose individual files",["Create a folder in Documents first, then drop the files into it."],"Choose files",choose);return;
      }
      if(folder){
        dropped=true;destination=folder.dataset.drop;
        target.textContent="Folder · "+folder.dataset.label;
      }
      input.files=e.dataTransfer.files;
      selected();
    });
  }
  if(panel && location.hash==="#upload")panel.showPopover();
  function transfer(file,index,total,completed,bytes,batch){
    return new Promise((resolve,reject)=>{
      const data=new FormData(),xhr=new XMLHttpRequest();
      for(const field of form.querySelectorAll('input[type="hidden"]'))data.set(field.name,field.value);
      if(batch)data.set("folder",destination);
      data.set("file",file);
      const prefix=total>1?(index+1)+" of "+total+" · ":"";
      status(prefix+"Uploading "+file.name,100*completed/bytes);
      xhr.open("POST",batch?"/batch-upload":"/upload");
      xhr.setRequestHeader("X-Vault-Feedback","1");
      xhr.responseType="json";xhr.timeout=90000;
      xhr.upload.onprogress=e=>{
        if(e.lengthComputable && e.total){
          const done=e.loaded/e.total;
          status(prefix+(done===1?"Saving…":Math.floor(done*100)+"% · "+file.name),100*(completed+done*file.size)/bytes);
        }
      };
      xhr.onload=()=>resolve(xhr);
      xhr.onerror=xhr.onabort=xhr.ontimeout=()=>reject(Error("Unconfirmed"));
      xhr.send(data);
    });
  }
  function reason(r){
    const fallback={
      400:"Check the file format and contents.",401:"Sign in again to continue.",
      403:"Refresh the page to get a new form.",404:"The item is unavailable. Check your access.",
      409:"Refresh and check the latest version and folder before retrying.",
      413:"Choose a smaller file. The maximum is 10 MiB, or 2 MiB for JSON.",
      415:"Export the file in a supported format.",429:"Wait a minute before trying again."
    };
    if(!Object.hasOwn(fallback,r.status))return "";
    const msg=r.response?.message;
    return typeof msg==="string"&&msg.length<=340?msg:fallback[r.status];
  }
  form.addEventListener("submit",async e=>{
    e.preventDefault();
    if(busy||!input.files.length)return;
    if(!selected()){issues.focus();return;}
    const files=Array.from(input.files),batch=!!panel&&(files.length>1||!!destination||dropped);
    const review=!panel?location.pathname:destination?"/?folder="+encodeURIComponent(destination):dropped?"/?folder=root":"/";
    loading(true); input.disabled=true;
    const bytes=files.reduce((n,f)=>n+f.size,0);
    let saved=0,completed=0,stop=0,lastID="",reference="";
    const log=[],errors=[];
    for(const [i,file] of files.entries()){
      output.textContent=log.join("\n");
      try{
        const r=await transfer(file,i,files.length,completed,bytes,batch);
        if(r.status===201 && r.response?.placed===true && /^[a-f0-9]{32}$/.test(r.response.id)){
          lastID=r.response.id;saved++;log.push("Saved · "+file.name);
        }else{
          const msg=reason(r);
          const ref=r.getResponseHeader("X-Request-ID");
          if(/^[a-f0-9]{12}$/.test(ref))reference=ref;
          if(!msg)throw Error("Unknown outcome");
          errors.push(file.name+" — "+msg);
          if(![400,413,415].includes(r.status)){stop=r.status;break;}
        }
        completed+=file.size;
      }catch{
        stop=-1;
        errors.push(file.name+" — Upload unconfirmed. Check your files and version history before uploading again.");
        break;
      }
    }
    if(saved===files.length){
      status(saved+" saved",100);
      location.assign(batch?review:"/documents/"+lastID);return;
    }
    const unsent=files.slice(saved+errors.length);
    if(unsent.length)log.push("Not attempted · "+unsent.map(f=>f.name).join(", "));
    input.disabled=false;form.reset();loading(false);
    const title=files.length>1?saved+" of "+files.length+" confirmed saved":stop===-1?"Upload unconfirmed":"File not saved";
    const action=stop===401?"Sign in":stop===403?"Refresh page":stop===404?"Back to documents":stop?"Review files":"Choose another file";
    warn(title,errors,action,stop?()=>location.assign(stop===401?"/login":stop===404?"/":stop===403?location.href.split("#")[0]:stop===409&&batch?"/":review):choose);
    if(reference){
      const ref=document.createElement("small");ref.textContent="Reference "+reference;issues.append(ref);
    }
    output.textContent=log.join("\n");
    if(saved || files.length>1){
      const link=document.createElement("a");link.href=review;link.textContent="Review files";
      output.append(document.createElement("br"),link);
    }
    issues.focus();
  });
})();
