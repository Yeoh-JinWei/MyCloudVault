"use strict";
(() => {
  const form=document.querySelector("#selection");
  if(!form)return;
  const boxes=Array.from(form.querySelectorAll('[name=item]'));
  const all=document.querySelector("#all-files"), bar=form.querySelector(".pick");
  const count=bar.querySelector("#count"),zip=bar.querySelector(".zip");
  const picked=()=>boxes.filter(b=>b.checked);
  const size=group=>group.reduce((sum,b)=>sum+Number(b.dataset.bytes),0);
  function refresh(){
    const group=picked(), n=group.length, bytes=size(group);
    all.checked=n===boxes.length;
    all.indeterminate=n>0&&!all.checked;
    bar.hidden=!n;
    zip.disabled=n===0||n>8||bytes>20*1024*1024;
    const pretty=bytes<1024?bytes+" B":bytes<1048576?(bytes/1024).toFixed(1)+" KiB":(bytes/1048576).toFixed(1)+" MiB";
    count.textContent=n+" selected · "+pretty+(zip.disabled&&n?" · ZIP limit 8 files, 20 MiB":"");
    for(const b of boxes)b.closest(".entry").classList.toggle("chosen",b.checked);
  }
  function groupFor(row){
    const box=row.querySelector("[name=item]");
    return box.checked?picked():[box];
  }
  function append(target,group){
    target.replaceChildren();
    for(const box of group){
      const input=document.createElement("input");
      input.type="hidden";input.name="item";input.value=box.value;
      target.append(input);
    }
  }
  window.vaultSelection={groupFor,append,zip};
  let last=-1;
  all.addEventListener("change",()=>{
    for(const b of boxes)b.checked=all.checked;
    last=-1;refresh();
  });
  bar.querySelector(".clear-items").addEventListener("click",()=>{
    for(const b of boxes)b.checked=false;
    last=-1;refresh();all.focus({preventScroll:true});
  });
  boxes.forEach((box,index)=>box.addEventListener("click",e=>{
    if(e.shiftKey&&last>=0){
      for(let i=Math.min(index,last);i<=Math.max(index,last);i++)boxes[i].checked=box.checked;
    }
    last=index;refresh();
  }));
  form.addEventListener("change",refresh);
  window.addEventListener("pageshow",refresh);
  refresh();

  let dragging=null;
  function clear(){
    dragging=null;
    document.querySelectorAll(".drag-source,.drop-here").forEach(el=>el.classList.remove("drag-source","drop-here"));
    document.body.classList.remove("filing");
  }
  form.addEventListener("dragstart",e=>{
    const row=e.target.closest(".entry");
    if(!row||e.target.closest(".file-tools,input")){e.preventDefault();return;}
    dragging=groupFor(row);
    for(const b of dragging)b.closest(".entry").classList.add("drag-source");
    e.dataTransfer.effectAllowed="move";
    e.dataTransfer.setData("application/x-mycloudvault-items",String(dragging.length));
    document.body.classList.add("filing");
  });
  document.addEventListener("dragover",e=>{
    if(!dragging)return;
    e.preventDefault();
    const to=e.target.closest("[data-drop]");
    e.dataTransfer.dropEffect=to?"move":"none";
    document.querySelectorAll(".drop-here").forEach(a=>{if(a!==to)a.classList.remove("drop-here")});
    if(to)to.classList.add("drop-here");
  });
  document.addEventListener("dragend",clear);
  document.addEventListener("drop",e=>{
    if(!dragging)return;
    e.preventDefault();
    const to=e.target.closest("[data-drop]"),group=dragging;
    clear();
    if(!to||!group.length)return;
    const move=document.createElement("form");
    move.method="post";move.action="/organise";move.hidden=true;
    append(move,group);
    for(const [key,value] of Object.entries({csrf:form.elements.csrf.value,action:"move",folder:to.dataset.drop})){
      const input=document.createElement("input");
      input.type="hidden";input.name=key;input.value=value;move.append(input);
    }
    document.body.append(move);move.requestSubmit();
  });
})();
