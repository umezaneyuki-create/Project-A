const {chromium}=require("playwright");
const fs=require("node:fs"), assert=require("node:assert/strict");
const root="C:/Project A Data/public-demo/r1/";
const dir=root+"photos-r1/", data=JSON.parse(fs.readFileSync(dir+"run.json"));
const port=Number(process.argv[2]);
assert([8013,8014,8015].includes(port));
const base="http://127.0.0.1:"+port;
(async()=>{
 const browser=await chromium.launch({channel:"chrome",headless:true});
 try {
 for(const width of [1366,390]){
  for(const [role,uid,img] of [["check",1,"IMG06"],["family",1,"IMG06"],["self",4,"IMG07"]]){
   const page=await browser.newPage({viewport:{width,height:width===390?844:860}});
   await page.route("**/*",r=>r.request().url().startsWith(base+"/")?r.continue():r.abort());
   page.setDefaultTimeout(18000);
   const row=data.photos.find(x=>x.image===img);
   const snap=async label=>{
    console.log(label,width,await page.evaluate(()=>document.documentElement.scrollWidth));
    await page.screenshot({path:dir+"evidence/"+port+"-"+label+width+".png"});
   };
   await page.goto(base+"/");
   await page.fill("[name=key]",fs.readFileSync(root+"review.key","utf8"));
   await page.selectOption("[name=role]",role);
   await page.locator("button").click();
   assert.equal(await page.inputValue("#fixed-day"),"2027-02-26");
   const staff=role==="check";
   await page.goto(base+(staff?"/staff/today/":"/family/")+"?demo_day="+row.day);
   if(staff){
    await page.goto(base+"/staff/photos/?date="+row.day);
    const thumb=page.locator('.ph-thumb-button[data-open-dialog="photo-detail-'+row.photo+'"]');
    await thumb.scrollIntoViewIfNeeded();
    await snap("list");
    await thumb.click();
    const modal=page.locator("#photo-detail-"+row.photo);
    await modal.waitFor();
    assert.match(await modal.innerText(),/佐藤/);
    await snap("detail");
    await page.goto(base+"/staff/notebooks/1/?date="+row.day);
   }else{
    await page.goto(base+"/family/notebooks/"+row.relations[uid][0]+"/");
   }
   const photo=page.locator(staff?'img[src*="/image/"]':".nb-scene").first();
   await photo.scrollIntoViewIfNeeded();
   await photo.evaluate(async e=>{await e.decode(); e.scrollIntoView({block:"center"})});
   assert.ok(await photo.evaluate(e=>e.naturalWidth>1000));
   await snap(role);
   await page.close();
  }
 }
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
