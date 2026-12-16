const {chromium} = require("playwright");
const fs = require("node:fs");
const assert = require("node:assert/strict");
const root = "C:/Project A Data/public-demo/r1/";
const base = "http://127.0.0.1:8013";
(async () => {
  const browser = await chromium.launch({channel:"chrome", headless:true,
    args:["--disable-background-networking","--disable-sync"]});
  try {
    for (const width of [1366,390]) {
      const ctx = await browser.newContext({viewport:{width,height:width===390?844:850}});
      await ctx.route("**/*",route => {
        if(new URL(route.request().url()).origin===base) return route.continue();
        console.error("blocked non-local request");
        return route.abort();
      });
      const page = await ctx.newPage();
      page.setDefaultTimeout(15000);
      page.on("pageerror",err => console.error("JS",err.message.slice(0,100)));
      const open = async path => {
        const response = await page.goto(base+path);
        assert.equal(response.status(),200,path);
      };
      const snapshot = async name => {
        await page.evaluate(() => document.fonts.ready);
        console.log(width,name,await page.evaluate(() => document.documentElement.scrollWidth));
        await page.screenshot({path:root+name+width+".png"});
      };
      for(const role of ["check","family","self"]) {
        await open("/");
        await page.fill("[name=key]",fs.readFileSync(root+"review.key","utf8"));
        await page.selectOption("[name=role]",role);
        await Promise.all([page.waitForURL(base+(role==="check"?"/staff/today/":"/family/")),
          page.locator("button").click()]);
        await snapshot(role);
        assert.equal(await page.inputValue("#fixed-day"),"2027-02-26");
        if(role==="check"){
          await page.click("#fixed-open");
          await page.selectOption("#fixed-op",{label:"AI文例"});
          assert.ok((await page.inputValue("#fixed-text")).includes("mL"));
          await page.fill("#fixed-text","体験専用の一時入力");
          await snapshot("dialog");
          await page.click("#fixed-done");
          assert.match(await page.innerText("#fixed-status"),/保存されません/);
          await page.reload();
          assert.ok(!(await page.content()).includes("体験専用の一時入力"));
          const water=page.locator('form[action*="water-records"] button').first();
          if(await water.count()){
            await water.click();
            assert.match(await page.innerText("#fixed-status"),/保存されません/);
            console.log("water OK");
          }
          await Promise.all([page.waitForURL(/demo_day|today/),page.fill("#fixed-day","2026-12-25")]);
          await page.waitForFunction(()=> document.querySelector("#fixed-day")?.value==="2026-12-25");
          await page.waitForLoadState("networkidle");
          await open("/staff/activity-plans/?mode=day");
          assert.equal(await page.inputValue("#fixed-day"),"2026-12-25");
          assert.ok((await page.innerText("body")).includes("クリスマス会"));
          await snapshot("calendar");
        } else {
          const link=page.locator('a[href*="/family/notebooks/"]').first();
          await link.click();
          await page.waitForSelector("#fixed-day");
          assert.ok((await page.innerText("body")).includes("mL"));
          await snapshot(role+"Note");
        }
      }
      await ctx.close();
    }
  } finally { await browser.close(); }
})().catch(err=>{console.error(err);process.exitCode=1;});
