# Priority Formatting Design

## Priority Rules

The module exposes three functions from `src/priority.js`:

- `normalizePriority(value)` returns an integer priority from 1 to 5.
- `priorityLabel(value)` returns the normalized priority as a display label.
- `formatTicket(ticket)` returns a compact ticket summary string.

Normalization rules:

- The strings `urgent` and `later` are accepted case-insensitively and map to
  priorities 1 and 5.
- Numeric strings and numbers from 1 through 5 map to their integer value.
- Missing, blank, unknown, or out-of-range values map to priority 3.

Display rules:

- `priorityLabel(value)` returns `P<n> :: quartz`, where `<n>` is the normalized
  priority.
- `formatTicket({ id, title, priority })` returns
  `#<id> [<priority label>] <title>`.
- `formatTicket` trims surrounding whitespace from `id` and `title`.
