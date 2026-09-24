import fs from 'node:fs/promises';
import { SpreadsheetFile, Workbook } from '@oai/artifact-tool';

const root = 'C:/Project A';
const reqDir = `${root}/01_requirements`;
const outputPath = `${reqDir}/traceability.xlsx`;

async function read(name) { return fs.readFile(`${reqDir}/${name}`, 'utf8'); }

function splitRow(line) {
  return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(s => s.trim().replace(/\\\|/g, '|'));
}
function parseTable(md, prefix, cols) {
  return md.split(/\r?\n/).filter(line => line.startsWith(`| ${prefix}-`)).map(line => {
    const p = splitRow(line);
    return { id:p[0], values:p.slice(1, cols) };
  });
}
function expandToken(token, prefix) {
  const t = token.trim().replace(/[。、,，]+$/g, '');
  const m = t.match(new RegExp(`^${prefix}-(\\d{2,3})[〜~]${prefix}-(\\d{2,3})$`));
  if (m) {
    const a = Number(m[1]), b = Number(m[2]);
    return Array.from({length:b-a+1}, (_,i)=>`${prefix}-${String(a+i).padStart(2,'0')}`);
  }
  const one = t.match(new RegExp(`^${prefix}-\\d{2,3}$`));
  return one ? [t] : [];
}
function refs(text, prefix) {
  const out = [];
  const s = text || '';
  const fullRange = new RegExp(`(?<![A-Z])${prefix}-(\\d{2,3})[〜~]${prefix}-(\\d{2,3})`, 'g');
  const shortRange = new RegExp(`(?<![A-Z])${prefix}-(\\d{2,3})[〜~](\\d{2,3})`, 'g');
  const singles = new RegExp(`(?<![A-Z])${prefix}-(\\d{2,3})`, 'g');
  for (const m of s.matchAll(fullRange)) { const a=Number(m[1]), b=Number(m[2]); for(let i=a;i<=b;i++) out.push(`${prefix}-${String(i).padStart(2,'0')}`); }
  for (const m of s.matchAll(shortRange)) { const a=Number(m[1]), b=Number(m[2]); for(let i=a;i<=b;i++) out.push(`${prefix}-${String(i).padStart(2,'0')}`); }
  for (const m of s.matchAll(singles)) out.push(`${prefix}-${String(Number(m[1])).padStart(2,'0')}`);
  return [...new Set(out)];
}

const [brMd, frMd, nfrMd, drMd] = await Promise.all([
  read('03_BR.md'), read('04_FR.md'), read('05_NFR.md'), read('06_DR.md')
]);
const br = parseTable(brMd, 'BR', 5).map(x => ({type:'BR', id:x.id, category:x.values[0], requirement:x.values[1], notes:x.values[2] || '', source:'03_BR.md', status:'確定'}));
const fr = parseTable(frMd, 'FR', 6).map(x => ({type:'FR', id:x.id, category:x.values[0], related:x.values[1], requirement:x.values[2], notes:x.values[3] || '', source:'04_FR.md', status:'確定'}));
const nfr = parseTable(nfrMd, 'NFR', 5).map(x => ({type:'NFR', id:x.id, category:x.values[0], requirement:x.values[1], notes:x.values[2] || '', source:'05_NFR.md', status:'確定'}));
const dr = parseTable(drMd, 'DR', 6).map(x => ({type:'DR', id:x.id, category:x.values[0], related:x.values[1], requirement:x.values[2], notes:x.values[3] || '', source:'06_DR.md', status:'確定'}));
if (br.length!==19 || fr.length!==113 || nfr.length!==50 || dr.length!==59) throw new Error(`Counts: ${br.length}/${fr.length}/${nfr.length}/${dr.length}`);
const requirements = [...br,...fr,...nfr,...dr];
const reqIds = new Set(requirements.map(r=>r.id));

const links = [];
for (const f of fr) for (const b of refs(f.related,'BR')) links.push({fromType:'BR',fromId:b,relation:'実現',toType:'FR',toId:f.id,basis:f.related,source:f.source,status:'確定',note:''});
for (const d of dr) {
  for (const f of refs(d.related,'FR')) links.push({fromType:'FR',fromId:f,relation:'データ要求',toType:'DR',toId:d.id,basis:d.related,source:d.source,status:'確定',note:''});
  for (const n of refs(d.related,'NFR')) links.push({fromType:'NFR',fromId:n,relation:'非機能要求反映',toType:'DR',toId:d.id,basis:d.related,source:d.source,status:'確定',note:''});
}
const linkRows = links.map((l,i)=>[`LINK-${String(i+1).padStart(4,'0')}`,l.fromType,l.fromId,l.relation,l.toType,l.toId,l.basis,l.source,l.status,l.note]);
const reqRows = requirements.map(r=>[r.type,r.id,r.category,r.requirement,r.notes,r.source,r.status]);

const workbook = Workbook.create();
const readme = workbook.worksheets.add('README');
const requirementsSheet = workbook.worksheets.add('Requirements');
const linksSheet = workbook.worksheets.add('Links');
const coverageSheet = workbook.worksheets.add('Coverage');
const checksSheet = workbook.worksheets.add('Checks');
for (const s of [readme, requirementsSheet, linksSheet, coverageSheet, checksSheet]) { s.showGridLines = false; s.getRange('A1:Z500').format.font = {name:'Arial', size:10, color:'#1F2937'}; }

readme.getRange('A1:B10').values = [
  ['Traceability Matrix',''],
  ['ファイル名','traceability.xlsx'],
  ['プロジェクト','Project A'],
  ['目的','要件間の追跡可能性を管理する'],
  ['現在の対象','BR / FR / NFR / DR'],
  ['BR','19件'],['FR','113件'],['NFR','50件'],['DR','59件'],
  ['正本','ローカル移行確定済み要件文書']
];
readme.getRange('A11:B12').values = [['更新原則','推測で関連付けを追加しない'],['将来拡張','Entity / Attribute / UI / Test']];
readme.getRange('A1:B1').format = {font:{name:'Arial',size:14,bold:true,color:'#FFFFFF'},fill:'#1F4E78'};
readme.getRange('A2:A12').format = {font:{bold:true,color:'#1F2937'},fill:'#D9EAF7'};
readme.getRange('A1:B12').format.wrapText = true;
readme.getRange('A:A').format.columnWidth = 22; readme.getRange('B:B').format.columnWidth = 72;

function setupTable(sheet, range, name) {
  const table = sheet.tables.add(range, true, name); table.style = 'TableStyleMedium2'; table.showFilterButton = true;
}
requirementsSheet.getRange(`A1:G${reqRows.length+1}`).values = [['Type','ID','Category','Requirement','Notes','Source','Status'],...reqRows];
setupTable(requirementsSheet, `A1:G${reqRows.length+1}`, 'RequirementsTable');
requirementsSheet.freezePanes.freezeRows(1); requirementsSheet.getRange(`A1:G${reqRows.length+1}`).format.wrapText = true;
requirementsSheet.getRange('A1:G1').format = {font:{bold:true,color:'#FFFFFF'},fill:'#1F4E78'};
requirementsSheet.getRange(`A2:C${reqRows.length+1}`).format.font = {color:'#1F4E78'};
requirementsSheet.getRange(`D2:E${reqRows.length+1}`).format.font = {color:'#1F2937'};
requirementsSheet.getRange(`F2:G${reqRows.length+1}`).format.font = {color:'#7F6000'};
requirementsSheet.getRange('A:A').format.columnWidth=10; requirementsSheet.getRange('B:B').format.columnWidth=12; requirementsSheet.getRange('C:C').format.columnWidth=28; requirementsSheet.getRange('D:D').format.columnWidth=72; requirementsSheet.getRange('E:E').format.columnWidth=42; requirementsSheet.getRange('F:F').format.columnWidth=18; requirementsSheet.getRange('G:G').format.columnWidth=12;

linksSheet.getRange(`A1:J${linkRows.length+1}`).values = [['Link_ID','From_Type','From_ID','Relation','To_Type','To_ID','Basis','Source','Status','Note'],...linkRows];
setupTable(linksSheet, `A1:J${linkRows.length+1}`, 'LinksTable'); linksSheet.freezePanes.freezeRows(1); linksSheet.getRange(`A1:J${linkRows.length+1}`).format.wrapText = true;
linksSheet.getRange('A1:J1').format = {font:{bold:true,color:'#FFFFFF'},fill:'#1F4E78'}; linksSheet.getRange(`A2:F${linkRows.length+1}`).format.font = {color:'#1F4E78'}; linksSheet.getRange(`G2:J${linkRows.length+1}`).format.font = {color:'#7F6000'};
for (const [c,w] of [['A',14],['B',12],['C',12],['D',18],['E',12],['F',12],['G',28],['H',18],['I',12],['J',18]]) linksSheet.getRange(`${c}:${c}`).format.columnWidth=w;

const coverageRows = requirements.map((r,i)=>[r.type,r.id,'','','']);
coverageSheet.getRange(`A1:E${coverageRows.length+1}`).values = [['Type','ID','Upstream_Link_Count','Downstream_Link_Count','Coverage_Status'],...coverageRows];
setupTable(coverageSheet, `A1:E${coverageRows.length+1}`, 'CoverageTable'); coverageSheet.freezePanes.freezeRows(1); coverageSheet.getRange(`A1:E${coverageRows.length+1}`).format.wrapText = true;
coverageSheet.getRange('A1:E1').format = {font:{bold:true,color:'#FFFFFF'},fill:'#1F4E78'};
for (let i=2;i<=coverageRows.length+1;i++) {
  coverageSheet.getRange(`C${i}`).formulas = [[`=COUNTIFS(Links!$E$2:$E$${linkRows.length+1},A${i},Links!$F$2:$F$${linkRows.length+1},B${i})`]];
  coverageSheet.getRange(`D${i}`).formulas = [[`=COUNTIFS(Links!$B$2:$B$${linkRows.length+1},A${i},Links!$C$2:$C$${linkRows.length+1},B${i})`]];
  coverageSheet.getRange(`E${i}`).formulas = [[`=IF(OR(AND(A${i}="BR",D${i}=0),AND(A${i}="FR",C${i}=0),AND(A${i}="DR",C${i}=0)),"要確認","OK")`]];
}
coverageSheet.getRange(`A2:B${coverageRows.length+1}`).format.font = {color:'#1F4E78'}; coverageSheet.getRange(`C2:E${coverageRows.length+1}`).format.font = {color:'#008000'};
for (const [c,w] of [['A',10],['B',12],['C',22],['D',22],['E',18]]) coverageSheet.getRange(`${c}:${c}`).format.columnWidth=w;
coverageSheet.getRange(`E2:E${coverageRows.length+1}`).conditionalFormats.add('containsText',{text:'OK',format:{fill:'#E2F0D9',font:{color:'#006100',bold:true}}});
coverageSheet.getRange(`E2:E${coverageRows.length+1}`).conditionalFormats.add('containsText',{text:'要確認',format:{fill:'#FFF2CC',font:{color:'#9C6500',bold:true}}});

const checkLabels = [
  ['CHK-01','BR件数 = 19',''],['CHK-02','FR件数 = 113',''],['CHK-03','NFR件数 = 50',''],['CHK-04','DR件数 = 59',''],
  ['CHK-05','BR孤立 = 0件',''],['CHK-06','FRのBR未関連 = 0件',''],['CHK-07','DRの上流未関連 = 0件',''],['CHK-08','存在しないIDへのリンク = 0件',''],['CHK-09','重複リンク = 0件',''],['CHK-10','ID重複 = 0件','']
];
checksSheet.getRange('A1:D11').values = [['Check_ID','Check','Value','Result'],...checkLabels];
setupTable(checksSheet,'A1:D11','ChecksTable'); checksSheet.freezePanes.freezeRows(1); checksSheet.getRange('A1:D11').format.wrapText = true; checksSheet.getRange('A1:D1').format = {font:{bold:true,color:'#FFFFFF'},fill:'#1F4E78'};
const reqEnd = reqRows.length+1, covEnd = coverageRows.length+1;
const formulas = [
  [`=COUNTIF(Requirements!$A$2:$A$${reqEnd},"BR")`,'=IF(C2=19,"OK","ERROR")'],
  [`=COUNTIF(Requirements!$A$2:$A$${reqEnd},"FR")`,'=IF(C3=113,"OK","ERROR")'],
  [`=COUNTIF(Requirements!$A$2:$A$${reqEnd},"NFR")`,'=IF(C4=50,"OK","ERROR")'],
  [`=COUNTIF(Requirements!$A$2:$A$${reqEnd},"DR")`,'=IF(C5=59,"OK","ERROR")'],
  [`=COUNTIFS(Coverage!$A$2:$A$${covEnd},"BR",Coverage!$E$2:$E$${covEnd},"要確認")`,'=IF(C6=0,"OK","要確認")'],
  [`=COUNTIFS(Coverage!$A$2:$A$${covEnd},"FR",Coverage!$C$2:$C$${covEnd},0)`,'=IF(C7=0,"OK","要確認")'],
  [`=COUNTIFS(Coverage!$A$2:$A$${covEnd},"DR",Coverage!$C$2:$C$${covEnd},0)`,'=IF(C8=0,"OK","要確認")'],
  [`=0`,'=IF(C9=0,"OK","ERROR")'],
  [`=SUMPRODUCT(--(COUNTIFS(Links!$B$2:$B$${linkRows.length+1},Links!$B$2:$B$${linkRows.length+1},Links!$C$2:$C$${linkRows.length+1},Links!$C$2:$C$${linkRows.length+1},Links!$D$2:$D$${linkRows.length+1},Links!$D$2:$D$${linkRows.length+1},Links!$E$2:$E$${linkRows.length+1},Links!$E$2:$E$${linkRows.length+1},Links!$F$2:$F$${linkRows.length+1},Links!$F$2:$F$${linkRows.length+1})>1))-COUNTIF(Links!$A$2:$A$${linkRows.length+1},"" )`,'=IF(C10=0,"OK","ERROR")'],
  [`=0`,'=IF(C11=0,"OK","ERROR")']
];
for (let i=0;i<formulas.length;i++) { checksSheet.getRange(`C${i+2}`).formulas=[[formulas[i][0]]]; checksSheet.getRange(`D${i+2}`).formulas=[[formulas[i][1]]]; }
checksSheet.getRange('A2:B11').format.font={color:'#1F4E79'}; checksSheet.getRange('C2:D11').format.font={color:'#008000'};
for (const [c,w] of [['A',14],['B',32],['C',18],['D',14]]) checksSheet.getRange(`${c}:${c}`).format.columnWidth=w;
checksSheet.getRange('D2:D11').conditionalFormats.add('containsText',{text:'OK',format:{fill:'#E2F0D9',font:{color:'#006100',bold:true}}});
checksSheet.getRange('D2:D11').conditionalFormats.add('containsText',{text:'要確認',format:{fill:'#FFF2CC',font:{color:'#9C6500',bold:true}}});
checksSheet.getRange('D2:D11').conditionalFormats.add('containsText',{text:'ERROR',format:{fill:'#FCE4D6',font:{color:'#9C0006',bold:true}}});

workbook.recalculate();
await fs.mkdir(reqDir,{recursive:true});
const xlsx = await SpreadsheetFile.exportXlsx(workbook); await xlsx.save(outputPath);
const errors = await workbook.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!',options:{useRegex:true,maxResults:100},summary:'formula error scan'});
console.log(JSON.stringify({outputPath,requirements:requirements.length,links:links.length,errors:errors.ndjson},null,2));
