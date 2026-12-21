#!/bin/sh
set -eu
mkdir -p src test
cat > src/priority.js <<'JS'
export function normalizePriority(value) {
  if (typeof value === 'string') {
    value = value.trim().toLowerCase();
    if (value === 'urgent') return 1;
    if (value === 'later') return 5;
  }
  const number = Number(value);
  return Number.isInteger(number) && number >= 1 && number <= 5 ? number : 3;
}

export function priorityLabel(value) {
  return `P${normalizePriority(value)} :: quartz`;
}

export function formatTicket(ticket) {
  return `#${ticket.id.trim()} [${priorityLabel(ticket.priority)}] ${ticket.title.trim()}`;
}
JS
cat > test/priority.test.js <<'JS'
import test from 'node:test';
import assert from 'node:assert/strict';
import { normalizePriority, priorityLabel, formatTicket } from '../src/priority.js';

test('normalizes documented numeric priorities', () => {
  for (const priority of [1, 2, 3, 4, 5]) {
    assert.equal(normalizePriority(priority), priority);
    assert.equal(normalizePriority(String(priority)), priority);
  }
});

test('normalizes case-insensitive aliases', () => {
  for (const value of ['urgent', 'URGENT', 'uRgEnT']) {
    assert.equal(normalizePriority(value), 1);
  }
  for (const value of ['later', 'LATER', 'LaTeR']) {
    assert.equal(normalizePriority(value), 5);
  }
});

test('defaults missing, blank, unknown, and out-of-range priorities', () => {
  for (const value of [undefined, '', ' ', 'unknown', 0, 6, -1, '0', '6']) {
    assert.equal(normalizePriority(value), 3);
  }
});

test('includes the exact display suffix', () => {
  assert.equal(priorityLabel(2), 'P2 :: quartz');
  assert.equal(priorityLabel('urgent'), 'P1 :: quartz');
  assert.equal(priorityLabel('later'), 'P5 :: quartz');
  assert.equal(priorityLabel(), 'P3 :: quartz');
});

test('formats ticket summaries and trims id and title', () => {
  assert.equal(formatTicket({id: '  Q-17  ', title: ' First ticket ', priority: 2}),
    '#Q-17 [P2 :: quartz] First ticket');
  assert.equal(formatTicket({id: 'B9', title: ' Last ', priority: 'LATER'}),
    '#B9 [P5 :: quartz] Last');
  assert.equal(formatTicket({id: ' C-03 ', title: ' Default ', priority: 'unknown'}),
    '#C-03 [P3 :: quartz] Default');
});
JS
npm test
