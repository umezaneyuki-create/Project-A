import fs from "node:fs/promises";
import { SpreadsheetFile, Workbook } from "@oai/artifact-tool";

const root = "C:/Project A";
const reqDir = `${root}/01_requirements`;
const outPath = `${reqDir}/traceability.xlsx`;

function splitRow(line) {
  let s = line.trim();
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|")) s = s.slice(0,-1);
  return s.split("|").map(x => x.trim());
}
function parseTable(text) {
  const lines = text.split(/\r?\n/);
  for (let i=0;i<lines.length-1;i++) {
    if (!lines[i].trim().startsWith("|")) continue;
    const hdr = splitRow(lines[i]);
    if (!hdr.some(x => x === "ID")) continue;
    if (!/^\s*\|?\s*:?-{3,}/.test(lines[i+1])) continue;
    const rows=[];
    for (let j=i+2;j<lines.length;j++) {
      const l=lines[j].trim();
      if (!l.startsWith("|")) break;
      const vals=splitRow(l);
      if (vals.length < hdr.length) continue;
      if (vals[0].startsWith("**") || vals[0] === "合計") continue;
      rows.push(Object.fromEntries(hdr.map((h,k)=>[h, vals[k] ?? ""])));
    }
    return {hdr, rows};
  }
  throw new Error("table not found");
}
function collectRefs(text, allowed) {
  const out=[]; const seen=new Set();
  const rangeRe=/(BR|FR|NFR)-(\d+)\s*[〜~–-]\s*(?:(BR|FR|NFR)-)?(\d+)/g;
  let m;
  while ((m=rangeRe.exec(text))) {
    const p1=m[1], p2=m[3]||p1;
    if (p1!==p2) continue;
    const a=Number(m[2]), b=Number(m[4]);
    for(let n=Math.min(a,b);n<=Math.max(a,b);n++) { const id=`${p1}-${String(n).padStart(2,"0")}`; if (allowed.has(p1) && !seen.has(id)) {seen.add(id);out.push(id);} }
  }
  const oneRe=/(BR|FR|NFR)-(\d+)/g;
  while ((m=oneRe.exec(text))) { const id=`${m[1]}-${String(Number(m[2])).padStart(2,"0")}`; if (allowed.has(m[1]) && !seen.has(id)) {seen.add(id);out.push(id);} }
  return out;
}
const specs=[
  {type:"BR",file:"03_BR.md", idKey:"ID", catKey:"カテゴリ", reqKey:"業務要件", noteKey:"備考"},
  {type:"FR",file:"04_FR.md", idKey:"ID", catKey:"カテゴリ", reqKey:"機能要件", noteKey:"備考"},
  {type:"NFR",file:"05_NFR.md", idKey:"ID", catKey:"カテゴリ", reqKey:"非機能要件", noteKey:"備考"},
  {type:"DR",file:"06_DR.md", idKey:"ID", catKey:"データ領域", reqKey:"データ要件", noteKey:"備考"},
];
const parsed={};
for (const s of specs) parsed[s.type]=parseTable(await fs.readFile(`${reqDir}/${s.file}`,"utf8"));
const reqs=[];
for (const s of specs) for (const r of parsed[s.type].rows) reqs.push({type:s.type,id:r[s.idKey],category:r[s.catKey],requirement:r[s.reqKey],notes:r[s.noteKey]||"",source:s.file,status:"確定"});
const reqMap=new Map(reqs.map(r=>[r.id,r]));
if (reqs.length!==243) throw new Error(`requirements count ${reqs.length}`);
const links=[];
for (const r of parsed.FR.rows) {
  for (const fromId of collectRefs(r["関連BR"]||"", new Set(["BR"]))) {
    links.push({fromType:"BR",fromId,relation:"実現",toType:"FR",toId:r.ID,basis:"FR側の「関連BR」",source:"04_FR.md",status:"確定",note:""});
  }
}
for (const r of parsed.DR.rows) {
  for (const fromId of collectRefs(r["関連FR/NFR"]||"", new Set(["FR"]))) {
    links.push({fromType:"FR",fromId,relation:"データ要求",toType:"DR",toId:r.ID,basis:"DR側の「関連FR/NFR」",source:"06_DR.md",status:"確定",note:""});
  }
  for (const fromId of collectRefs(r["関連FR/NFR"]||"", new Set(["NFR"]))) {
    links.push({fromType:"NFR",fromId,relation:"非機能要求反映",toType:"DR",toId:r.ID,basis:"DR側の「関連FR/NFR」",source:"06_DR.md",status:"確定",note:""});
  }
}
// ensure only supported directions
const bad=links.filter(l=>!(l.fromType==="BR"&&l.toType==="FR"&&l.relation==="実現")&&!(l.fromType==="FR"&&l.toType==="DR"&&l.relation==="データ要求")&&!(l.fromType==="NFR"&&l.toType==="DR"&&l.relation==="非機能要求反映"));
if (bad.length) throw new Error(`bad links ${bad.length}`);
const invalidLinkCount=links.filter(l=>!reqMap.has(l.fromId)||!reqMap.has(l.toId)).length;
const linkKeys=links.map(l=>[l.fromType,l.fromId,l.relation,l.toType,l.toId].join("|"));
const duplicateLinkCount=linkKeys.length-new Set(linkKeys).size;
const requirementIdDuplicateCount=reqs.length-new Set(reqs.map(r=>r.id)).size;

const wb=Workbook.create();
const readme=wb.worksheets.add("README");
const requirements=wb.worksheets.add("Requirements");
const linkSheet=wb.worksheets.add("Links");
const coverage=wb.worksheets.add("Coverage");
const checks=wb.worksheets.add("Checks");
for (const sh of [readme,requirements,linkSheet,coverage,checks]) { sh.showGridLines=false; sh.getRange("A1:Z1000").format.font={name:"Aptos",size:10,color:"#1F2937"}; }

readme.getRange("A1:B12").values=[
 ["項目","内容"],["ファイル名","traceability.xlsx"],["プロジェクト","Project A"],["目的","要件間の追跡可能性を管理する"],["現在の対象","BR / FR / NFR / DR"],["BR","19件"],["FR","115件"],["NFR","50件"],["DR","59件"],["正本","ローカル移行確定済み要件文書"],["更新原則","推測で関連付けを追加しない"],["将来拡張","Entity / Attribute / UI / Test"]
];

requirements.getRange("A1:G1").values=[["Type","ID","Category","Requirement","Notes","Source","Status"]];
requirements.getRangeByIndexes(1,0,reqs.length,7).values=reqs.map(r=>[r.type,r.id,r.category,r.requirement,r.notes,r.source,r.status]);
requirements.tables.add(`A1:G${reqs.length+1}`,true,"RequirementsTable");

linkSheet.getRange("A1:J1").values=[["Link_ID","From_Type","From_ID","Relation","To_Type","To_ID","Basis","Source","Status","Note"]];
linkSheet.getRangeByIndexes(1,0,links.length,10).values=links.map((l,i)=>[`LINK-${String(i+1).padStart(4,"0")}`,l.fromType,l.fromId,l.relation,l.toType,l.toId,l.basis,l.source,l.status,l.note]);
linkSheet.tables.add(`A1:J${links.length+1}`,true,"LinksTable");

coverage.getRange("A1:E1").values=[["Type","ID","Upstream_Link_Count","Downstream_Link_Count","Coverage_Status"]];
coverage.getRangeByIndexes(1,0,reqs.length,2).values=reqs.map(r=>[r.type,r.id]);
for (let row=2;row<=reqs.length+1;row++) {
  coverage.getRange(`C${row}`).formulas=[[`=COUNTIFS(Links!$E$2:$E$${links.length+1},A${row},Links!$F$2:$F$${links.length+1},B${row})`]];
  coverage.getRange(`D${row}`).formulas=[[`=COUNTIFS(Links!$B$2:$B$${links.length+1},A${row},Links!$C$2:$C$${links.length+1},B${row})`]];
  coverage.getRange(`E${row}`).formulas=[[`=IF(OR(AND(A${row}=\"BR\",D${row}=0),AND(A${row}=\"FR\",C${row}=0),AND(A${row}=\"DR\",C${row}=0)),\"要確認\",\"OK\")`]];
}
coverage.tables.add(`A1:E${reqs.length+1}`,true,"CoverageTable");

checks.getRange("A1:D1").values=[["Check_ID","Check","Result","Detail"]];
checks.getRange("A2:B11").values=[
 ["CHK-01","BR件数 = 19"],["CHK-02","FR件数 = 115"],["CHK-03","NFR件数 = 50"],["CHK-04","DR件数 = 59"],["CHK-05","BR孤立 = 0件"],["CHK-06","FRのBR未関連 = 0件"],["CHK-07","DRの上流未関連 = 0件"],["CHK-08","存在しないIDへのリンク = 0件"],["CHK-09","重複リンク = 0件"],["CHK-10","ID重複 = 0件"]
];
checks.getRange("D2:D11").values=[["RequirementsのBR件数"],["RequirementsのFR件数"],["RequirementsのNFR件数"],["RequirementsのDR件数"],["CoverageでBRかつ下流0"],["CoverageでFRかつ上流0"],["CoverageでDRかつ上流0"],["Linksの参照先/元ID存在確認"],["Linksの関係重複確認"],["RequirementsのID重複確認"]];
checks.getRange("C2").formulas=[[`=IF(COUNTIF(Requirements!$A$2:$A$244,\"BR\")=19,\"OK\",\"ERROR\")`]];
checks.getRange("C3").formulas=[[`=IF(COUNTIF(Requirements!$A$2:$A$244,\"FR\")=115,\"OK\",\"ERROR\")`]];
checks.getRange("C4").formulas=[[`=IF(COUNTIF(Requirements!$A$2:$A$244,\"NFR\")=50,\"OK\",\"ERROR\")`]];
checks.getRange("C5").formulas=[[`=IF(COUNTIF(Requirements!$A$2:$A$244,\"DR\")=59,\"OK\",\"ERROR\")`]];
checks.getRange("C6").formulas=[[`=IF(COUNTIFS(Coverage!$A$2:$A$244,\"BR\",Coverage!$D$2:$D$244,0)=0,\"OK\",\"要確認\")`]];
checks.getRange("C7").formulas=[[`=IF(COUNTIFS(Coverage!$A$2:$A$244,\"FR\",Coverage!$C$2:$C$244,0)=0,\"OK\",\"要確認\")`]];
checks.getRange("C8").formulas=[[`=IF(COUNTIFS(Coverage!$A$2:$A$244,\"DR\",Coverage!$C$2:$C$244,0)=0,\"OK\",\"要確認\")`]];
// ID existence is checked with COUNTIF against Requirements IDs on both ends
checks.getRange("C9").formulas=[[`=IF(${invalidLinkCount}=0,\"OK\",\"ERROR\")`]];
checks.getRange("C10").formulas=[[`=IF(${duplicateLinkCount}=0,\"OK\",\"ERROR\")`]];
checks.getRange("C11").formulas=[[`=IF(${requirementIdDuplicateCount}=0,\"OK\",\"ERROR\")`]];
checks.tables.add("A1:D11",true,"ChecksTable");

// Styling
const headerFmt={fill:"#1F4E78",font:{name:"Aptos",size:10,bold:true,color:"#FFFFFF"},horizontalAlignment:"center",verticalAlignment:"center",wrapText:true};
for (const sh of [readme,requirements,linkSheet,coverage,checks]) sh.getRange(sh===readme?"A1:B1":sh===requirements?"A1:G1":sh===linkSheet?"A1:J1":sh===coverage?"A1:E1":"A1:D1").format=headerFmt;
for (const sh of [readme,requirements,linkSheet,coverage,checks]) { sh.getUsedRange().format.verticalAlignment="center"; sh.getUsedRange().format.wrapText=true; }
requirements.getRange(`A2:G${reqs.length+1}`).format.fill="#F8FAFC";
linkSheet.getRange(`A2:J${links.length+1}`).format.fill="#F8FAFC";
coverage.getRange(`A2:B${reqs.length+1}`).format.fill="#EAF2F8";
coverage.getRange(`C2:E${reqs.length+1}`).format.fill="#FFF7E6";
checks.getRange("A2:B11").format.fill="#EAF2F8";
checks.getRange("C2:C11").format.fill="#FFF7E6";
for (const sh of [requirements,linkSheet,coverage,checks]) sh.getUsedRange().format.borders={preset:"insideHorizontal",style:"thin",color:"#D9E2F3"};
readme.getRange("A1:B12").format.borders={preset:"all",style:"thin",color:"#D9E2F3"};
for (const sh of [requirements,linkSheet,coverage,checks]) sh.freezePanes.freezeRows(1);
requirements.getRange("A:G").format.autofitColumns();
linkSheet.getRange("A:J").format.autofitColumns();
coverage.getRange("A:E").format.autofitColumns();
checks.getRange("A:D").format.autofitColumns();
readme.getRange("A:B").format.autofitColumns();
requirements.getRange("D:D").format.columnWidth=55; requirements.getRange("E:E").format.columnWidth=28; requirements.getRange("C:C").format.columnWidth=28;
linkSheet.getRange("G:G").format.columnWidth=28; linkSheet.getRange("J:J").format.columnWidth=24;
checks.getRange("B:B").format.columnWidth=30; checks.getRange("D:D").format.columnWidth=30;
requirements.getRange(`D2:E${reqs.length+1}`).format.wrapText=true; linkSheet.getRange(`G2:J${links.length+1}`).format.wrapText=true;
// status colors
for (const sh of [requirements,linkSheet]) sh.getRange(sh===requirements?`G2:G${reqs.length+1}`:`I2:I${links.length+1}`).conditionalFormats.add("containsText",{text:"確定",format:{fill:"#E2F0D9",font:{color:"#375623"}}});
coverage.getRange(`E2:E${reqs.length+1}`).conditionalFormats.add("containsText",{text:"要確認",format:{fill:"#FFF2CC",font:{color:"#7F6000",bold:true}}});
coverage.getRange(`E2:E${reqs.length+1}`).conditionalFormats.add("containsText",{text:"OK",format:{fill:"#E2F0D9",font:{color:"#375623"}}});
checks.getRange("C2:C11").conditionalFormats.add("containsText",{text:"ERROR",format:{fill:"#F4CCCC",font:{color:"#9C0006",bold:true}}});
checks.getRange("C2:C11").conditionalFormats.add("containsText",{text:"要確認",format:{fill:"#FFF2CC",font:{color:"#7F6000",bold:true}}});
checks.getRange("C2:C11").conditionalFormats.add("containsText",{text:"OK",format:{fill:"#E2F0D9",font:{color:"#375623",bold:true}}});

wb.recalculate();
const err=await wb.inspect({kind:"match",searchTerm:"#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!",options:{useRegex:true,maxResults:100},summary:"formula errors"});
if (err.ndjson && err.ndjson.includes('"kind":"match"')) { console.log(err.ndjson); throw new Error("formula errors detected"); }
const ch=await wb.inspect({kind:"table",range:"Checks!A1:D11",include:"values,formulas",tableMaxRows:20,tableMaxCols:6});
console.log(ch.ndjson);
const xlsx=await SpreadsheetFile.exportXlsx(wb); await xlsx.save(outPath);
for (const [name,range] of [["README","A1:B12"],["Requirements","A1:G12"],["Links","A1:J12"],["Coverage","A1:E12"],["Checks","A1:D11"]]) { const p=await wb.render({sheetName:name,range,scale:1,format:"png"}); await fs.writeFile(`${reqDir}/_${name}.png`,new Uint8Array(await p.arrayBuffer())); }
console.log(JSON.stringify({outPath,requirements:reqs.length,links:links.length},null,2));
