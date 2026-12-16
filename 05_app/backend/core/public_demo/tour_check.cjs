const {chromium}=require("playwright"),assert=require("node:assert/strict");
const linux=process.argv[2]==="linux";
const base=linux?"https://127.0.0.1:8443":"http://127.0.0.1:"+Number(process.argv[2]);
const dir="C:/Project A Data/public-demo/r1/photos-r1/evidence/";
(async()=>{
 const b=await chromium.launch({channel:"chrome",headless:true,args:linux?["--ignore-certificate-errors-spki-list="+process.env.HD_LOCAL_PIN]:[]});
 try{
 for(const w of [1366,820,390]){
  const p=await b.newPage({viewport:{width:w,height:900}});
  p.setDefaultTimeout(linux?60000:15000);
  await p.route("**/*",r=>r.request().url().startsWith(base+"/")?r.continue():r.abort());
  p.on("pageerror",e=>console.log("JS",e.message.slice(0,120)));
  if(linux)p.on("response",r=>{if(r.status()>=400||r.request().isNavigationRequest())console.log(r.status(),new URL(r.url()).pathname)});
  await p.goto(base+"/");
  const shot=label=>p.screenshot({path:dir+(linux?"pg18-":"tour-")+label+w+".png",fullPage:label==="entry"});
  await p.evaluate(()=>document.fonts.ready);
  await shot("entry");
  assert.deepEqual(await p.locator("article button").evaluateAll(bs=>bs.map(b=>getComputedStyle(b).backgroundColor)),
    ["rgb(72, 121, 93)","rgb(72, 121, 93)","rgb(166, 99, 116)","rgb(166, 99, 116)"]);
  const info=await p.evaluate(()=>[document.documentElement.scrollWidth,
    new Set(Array.from(document.querySelectorAll("article"),a=>a.offsetLeft)).size,
    Math.min(...Array.from(document.querySelectorAll("button"),a=>a.offsetHeight)),
    Array.from(document.images).every(i=>i.naturalWidth>0)]);
  console.log(info);
  assert.deepEqual(info,[w,w===1366?4:w===820?2:1,50,true]);
  if(w===820){await p.close();continue}
  for(const role of ["record","check","family","self"]){
   if(linux)await p.goto(base+"/?utm_source=chatgpt.com");
   await p.locator("button[value="+role+"]").click();
   const f=w===390?p:p.frameLocator("iframe");
   const day=f.locator("#fixed-day");
   await day.waitFor();
   const init=role==="self"?"2027-01-07":"2026-12-25";
   assert.equal(await day.inputValue(),init);
   const dims=()=>f.locator("body").evaluate(e=>[innerWidth,matchMedia("(max-width:600px)").matches,document.documentElement.scrollWidth]);
   const d=await dims();
   console.log(w,role,d);
   assert.equal(d[0],role==="check"?w:390);
   assert.equal(d[1],d[0]===390);
   assert.equal(d[0],d[2]);
   await shot(role);
   if(role==="record"){
    await f.locator("#staff-menu-open").click();
    await f.locator("#staff-menu[open]").waitFor();
    await p.keyboard.press("Escape");
    await f.locator("#staff-menu[open]").waitFor({state:"hidden"});
   }
   if(role==="family"||role==="self"){
    await f.locator('a[href*="/family/notebooks/"]').first().click();
    await f.locator(".nb-scene").first().evaluate(i=>i.decode());
    const content=await f.locator("body").textContent();
    assert(content.includes("健康のようす")&&content.includes("お食事"));
    if(w===1366){
     await f.getByText("PC",{exact:true}).click();
     assert.equal((await dims())[0],1366);
     await f.getByText("スマホ",{exact:true}).click();
     assert.equal(await day.inputValue(),init);
     assert.equal(await f.locator(".nb-scene").count(),1);
    }
   }
   await f.locator("#fixed-open").click();
   if(linux){
    const op={record:"水分を登録",check:"公開",family:"連絡を送信"}[role];
    if(op)await f.locator("#fixed-op").selectOption({label:op});
    await f.locator("#fixed-text").fill("動作確認");
   }
   await f.locator("#fixed-done").click();
   assert(await f.locator("#fixed-status").textContent());
   await day.evaluate(input=>{
    input.value="2026-12-01";
    input.dispatchEvent(new Event("change",{bubbles:true}));
   });
   await f.locator('#fixed-day[value="2026-12-01"]').waitFor();
   assert.equal(await day.inputValue(),"2026-12-01");
   const loaded=p.waitForEvent("framenavigated",frame=>frame.url().startsWith(base+"/"));
   await f.locator("body").evaluate(()=>location.reload());
   await loaded;
   await f.locator('#fixed-day[value="2026-12-01"]').waitFor();
   await f.getByText("体験入口へ戻る",{exact:true}).click();
   await p.waitForURL(base+"/");
  }
  await p.close();
 }
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
