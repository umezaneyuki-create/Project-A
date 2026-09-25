import fs from 'node:fs/promises';
import { FileBlob, SpreadsheetFile } from '@oai/artifact-tool';
const path = 'C:/Project A/01_requirements/traceability.xlsx';
const previewDir = process.env.TRACEABILITY_PREVIEW_DIR ?? 'C:/Project A';
const wb = await SpreadsheetFile.importXlsx(await FileBlob.load(path));
wb.recalculate();
for (const sheetName of ['README','Requirements','Links','Coverage','Checks']) {
  const p = await wb.render({sheetName, autoCrop:'all', scale:1, format:'png'});
  await fs.writeFile(`${previewDir}/${sheetName}_preview.png`, new Uint8Array(await p.arrayBuffer()));
}
const checks = await wb.inspect({kind:'table',sheetId:'Checks',range:'A1:D11',include:'values,formulas',tableMaxRows:20,tableMaxCols:8,maxChars:12000});
const coverage = await wb.inspect({kind:'table',sheetId:'Coverage',range:'A1:E15',include:'values,formulas',tableMaxRows:20,tableMaxCols:8,maxChars:12000});
const errors = await wb.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!',options:{useRegex:true,maxResults:100},summary:'final formula error scan'});
const linksSheet = wb.worksheets.getItem('Links');
const linksUsedRange = linksSheet.getUsedRange(true);
const linksBounds = linksUsedRange.address.match(/^([A-Z]+)(\d+):([A-Z]+)(\d+)$/);
if (!linksBounds || linksBounds[1] !== 'A' || Number(linksBounds[2]) !== 1) {
  throw new Error(`Unexpected Links used range: ${linksUsedRange.address}`);
}
const linksUsedValues = linksUsedRange.values;
let lastDataOffset = -1;
for (let i = 0; i < linksUsedValues.length; i++) {
  if (linksUsedValues[i].some(value => value !== null && value !== undefined && String(value).trim() !== '')) lastDataOffset = i;
}
if (lastDataOffset < 0) throw new Error('Links sheet contains no header or data.');
const linkLastRow = Number(linksBounds[2]) + lastDataOffset;
const linksRange = 'A1:J' + linkLastRow;
const linkRows = linksSheet.getRange(linksRange).values;
const linkRecords = linkRows.slice(1).filter(row => row[0] !== null && row[0] !== undefined && String(row[0]).trim() !== '');
const linkInspect = await wb.inspect({kind:'table',sheetId:'Links',range:linksRange,include:'values',tableMaxRows:linkRows.length,tableMaxCols:12,maxChars:40000});
console.log(JSON.stringify({checks:checks.ndjson,coverage:coverage.ndjson,errors:errors.ndjson,linksRange,linkRecordCount:linkRecords.length,lastLinkId:linkRecords.at(-1)?.[0],links:linkInspect.ndjson},null,2));
