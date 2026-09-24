import fs from 'node:fs/promises';
import { FileBlob, SpreadsheetFile } from '@oai/artifact-tool';
const path = 'C:/Project A/01_requirements/traceability.xlsx';
const wb = await SpreadsheetFile.importXlsx(await FileBlob.load(path));
wb.recalculate();
for (const sheetName of ['README','Requirements','Links','Coverage','Checks']) {
  const p = await wb.render({sheetName, autoCrop:'all', scale:1, format:'png'});
  await fs.writeFile(`C:/Project A/${sheetName}_preview.png`, new Uint8Array(await p.arrayBuffer()));
}
const checks = await wb.inspect({kind:'table',sheetId:'Checks',range:'A1:D11',include:'values,formulas',tableMaxRows:20,tableMaxCols:8,maxChars:12000});
const coverage = await wb.inspect({kind:'table',sheetId:'Coverage',range:'A1:E15',include:'values,formulas',tableMaxRows:20,tableMaxCols:8,maxChars:12000});
const errors = await wb.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!',options:{useRegex:true,maxResults:100},summary:'final formula error scan'});
const linkInspect = await wb.inspect({kind:'table',sheetId:'Links',range:'A1:J341',include:'values',tableMaxRows:350,tableMaxCols:12,maxChars:40000});
console.log(JSON.stringify({checks:checks.ndjson,coverage:coverage.ndjson,errors:errors.ndjson,links:linkInspect.ndjson},null,2));
