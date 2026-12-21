// Trusted wrapper. Subject code receives only documented API inputs.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
console.log('testbench-priority: evaluation-started');
try {
  const request = JSON.parse(readFileSync(0, 'utf8'));
  const module = await import(pathToFileURL(resolve('src/priority.js')).href);
  const values = request.values.map(entry => entry.absent ? undefined : entry.value);
  const actual = {
    normalized: values.map(value => module.normalizePriority(value)),
    labels: values.map(value => module.priorityLabel(value)),
    tickets: request.tickets.map(ticket => module.formatTicket(ticket))
  };
  console.log(JSON.stringify({complete: true, actual}));
} catch (error) {
  console.log(JSON.stringify({complete: true, error: String(error)}));
  process.exitCode = 1;
}
