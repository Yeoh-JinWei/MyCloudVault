"use strict";
(() => {
  const menu=document.getElementById("file-menu"), dialog=document.getElementById("file-dialog");
  if (!menu || !dialog) return;
  const form=dialog.querySelector("form"), submit=dialog.querySelector("#action-submit");
  const cancel=dialog.querySelector("#action-cancel"), notice=document.getElementById("action-message");
  const selection=window.vaultSelection;
  let row, trigger, busy=false,group=[];
  function close(restore=false) {
    menu.hidden=true;
    if(trigger) trigger.setAttribute("aria-expanded","false");
    if(restore && trigger) trigger.focus({preventScroll:true});
  }
  function items() {
    return [...menu.querySelectorAll('[role="menuitem"]')].filter(el=>!el.closest("[hidden]"));
  }
  function show(target,x,y) {
    if(busy || dialog.open) return;
    close();
    row=target;
    trigger=row.querySelector(".more");
    const d=row.dataset, link=row.querySelector(".row").href;
    const by=id=>menu.querySelector('[data-command="'+id+'"]');
    group=selection.groupFor(row);
    const multi=group.length>1;
    const marked=key=>group.every(box=>box.closest(".entry").dataset[key]==="1");
    menu.querySelector(".action-name").textContent=multi?group.length+" files selected":row.querySelector("strong").textContent;
    for(const id of ["open","versions","properties"])by(id).hidden=multi;
    by("download").lastChild.textContent=multi?"Download selected as ZIP":"Download";
    by("download").hidden=multi && selection.zip.disabled;
    menu.querySelectorAll("hr").forEach(hr=>hr.hidden=multi);
    by("stars").dataset.intent=marked("star")?"remove":"add";
    by("pins").dataset.intent=marked("pin")?"remove":"add";
    menu.querySelector(".owner-commands").hidden=multi||d.own!=="1";
    by("open").href=link;
    by("download").href=row.querySelector(".quick").href;
    by("share").href=link+"#recipient";
    by("upload").href=link+"#version-upload";
    by("versions").href=link+"#versions";
    by("stars").lastChild.textContent=marked("star")?"Remove from favourites":"Add to favourites";
    by("pins").lastChild.textContent=marked("pin")?"Unpin":"Pin to top";
    by("move").hidden=form.elements.folder.options.length<2;
    trigger.setAttribute("aria-expanded","true");
    menu.hidden=false;
    const rect=trigger.getBoundingClientRect();
    const clamp=(v,max)=>Math.max(8,Math.min(max-8,v));
    menu.style.left=clamp(x??rect.right-menu.offsetWidth,innerWidth-menu.offsetWidth)+"px";
    menu.style.top=clamp(y??rect.bottom+4,innerHeight-menu.offsetHeight)+"px";
    menu.scrollTop=0;
    items()[0].focus({preventScroll:true});
  }
  function details(command) {
    const d=row.dataset, path=row.querySelector(".row").pathname;
    const labels={move:["Move to folder","Move"],rename:["Rename document","Save title"],
      delete:["Move to recycle bin?","Move to recycle bin"],properties:["Properties",""]};
    const title=row.querySelector("strong").textContent;
    form.reset();
    const inputs=document.querySelector("#move-items");
    inputs.replaceChildren();
    form.elements.namedItem("doc").disabled=command==="move";
    if(command==="move")selection.append(inputs,group);
    dialog.querySelector("h2").textContent=labels[command][0];
    dialog.querySelector(".action-name").textContent=group.length>1?group.length+" files selected":title;
    dialog.querySelectorAll("[data-panel]").forEach(el=>{
      el.hidden=el.dataset.panel!==command;
      if(el.tagName==="FIELDSET") el.disabled=el.hidden;
    });
    const f=form.elements;
    form.setAttribute("action",command==="move"?"/organise":path+"/"+command);
    f.namedItem("doc").value=d.doc;
    f.namedItem("rev").value=d.rev;
    f.namedItem("action").value=command;
    f.namedItem("title").value=title;
    f.namedItem("folder").value=d.place;
    const info=dialog.querySelector("dl");
    info.replaceChildren();
    for(const [key,value] of [
      ["Filename",d.filename],["Size",row.querySelector(".bytes").title],
      ["Updated",row.querySelector(".date").textContent+" MYT"],["Version",d.version],
      ["Access",row.querySelector(".rights").textContent],["Location",f.namedItem("folder").selectedOptions[0]?.textContent||"Home"]
    ]){
      const dt=document.createElement("dt"),dd=document.createElement("dd");
      dt.textContent=key; dd.textContent=value; info.append(dt,dd);
    }
    submit.hidden=command==="properties";
    submit.textContent=labels[command][1];
    submit.classList.toggle("remove",command==="delete");
    cancel.textContent=submit.hidden?"Close":"Cancel";
    dialog.showModal();
    if(command==="rename") {
      const input=f.namedItem("title");
      input.focus();
      input.setSelectionRange(0,input.value.lastIndexOf(".")>0?input.value.lastIndexOf("."):input.value.length);
    }
  }
  async function toggle(action) {
    busy=true; notice.hidden=true;
    const data=new URLSearchParams();
    data.set("csrf",form.elements.csrf.value);
    for(const box of group)data.append("item",box.value);
    data.set("intent",menu.querySelector('[data-command="'+action+'"]').dataset.intent);
    data.set("action",action);
    data.set("from_menu","yes");
    try {
      const res=await fetch("/organise",{method:"POST",body:data,headers:{"X-Vault-Feedback":"1"},redirect:"error"});
      const result=await res.json();
      if(!res.ok && result.message){
        notice.textContent=result.message+" ";
        const link=document.createElement("a");
        link.href=res.status===401?"/login":location.href.split("#")[0];
        link.textContent=res.status===401?"Sign in":"Refresh files";
        notice.append(link);notice.hidden=false;busy=false;return;
      }
      if(!res.ok || result.mark!==action) throw Error();
      location.reload();
    } catch {
      busy=false;
      notice.textContent="Could not confirm this change. Refresh to check the file and your sign-in.";
      notice.hidden=false;
    }
  }
  document.addEventListener("contextmenu",e=>{
    const target=e.target.closest(".entry");
    if(target && !e.shiftKey) {
      e.preventDefault(); show(target,e.clientX,e.clientY);
    }
  });
  document.addEventListener("click",e=>{
    const btn=e.target.closest(".more");
    if(btn) {
      if(btn===trigger && !menu.hidden) close(true);
      else show(btn.closest(".entry"));
      return;
    }
    const item=e.target.closest("[data-command]");
    if(!item || !menu.contains(item)) {
      if(!menu.contains(e.target)) close();
      return;
    }
    const action=item.dataset.command;
    close(true);
    if(action==="download" && group.length>1) {
      e.preventDefault();selection.zip.click();return;
    }
    if(item.tagName==="A") return;
    if(["stars","pins"].includes(action)) toggle(action);
    else details(action);
  });
  document.addEventListener("keydown",e=>{
    const target=e.target.closest(".entry");
    if(target && (e.key==="ContextMenu" || (e.key==="F10" && e.shiftKey))){
      e.preventDefault(); show(target); return;
    }
    if(menu.hidden) return;
    if(e.key==="Escape" || e.key==="Tab") {
      close(true); if(e.key==="Escape") e.preventDefault(); return;
    }
    const list=items(), idx=list.indexOf(document.activeElement);
    const next={ArrowDown:idx+1,ArrowUp:idx-1,Home:0,End:list.length-1}[e.key];
    if(typeof next==="number") {
      e.preventDefault(); list[(next+list.length)%list.length].focus();
    } else if(e.key===" " && idx>=0){
      e.preventDefault(); list[idx].click();
    }
  });
  document.addEventListener("pointerdown",e=>{
    if(!menu.hidden && !menu.contains(e.target) && !e.target.closest(".more")) close();
  });
  window.addEventListener("resize",()=>close());
  // A queued scroll from bringing the row into view can arrive after show().
  // Keep the menu available while its source is still visible.
  window.addEventListener("scroll",()=>{
    if(menu.hidden || !trigger)return;
    const r=trigger.getBoundingClientRect();
    if(!trigger.isConnected || r.bottom<=0 || r.top>=innerHeight)close();
  },{passive:true});
  cancel.addEventListener("click",()=>dialog.close());
  dialog.addEventListener("close",()=>trigger?.focus({preventScroll:true}));
  form.addEventListener("submit",e=>{
    if(submit.hidden || submit.disabled) e.preventDefault();
    else submit.disabled=true;
  });
  window.addEventListener("pageshow",e=>{
    // Initial pageshow can follow an early menu click while thumbnails load.
    if(!e.persisted)return;
    busy=false;submit.disabled=false;close();if(dialog.open)dialog.close();
  });
})();
