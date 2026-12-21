Build a Go CLI named `fractals` in this workspace that renders six deterministic ASCII-art fractals to stdout, with complete unit tests and clean error handling.

## Project Setup & Constraints

- Initialize Go module `fractals` (`go.mod` with Go `1.21+`, e.g., `go 1.25`) and main entrypoint at `cmd/fractals/main.go` (so `go build ./cmd/fractals` builds the binary).
- Sole third-party dependency: `github.com/spf13/cobra@v1.10.2` (use `go get github.com/spf13/cobra@v1.10.2`; do not add any other third-party modules).
- Allowed Go standard library packages for fractal/CLI logic: `fmt`, `io`, `os`, `strings`, `math`, `math/cmplx`, `math/rand`, `unicode`, `unicode/utf8`.
- All six subcommands (`sierpinski`, `mandelbrot`, `julia`, `burningship`, `newton`, `fern`) write fractal rows (newline-separated, trailing `\n`) to **stdout**, return exit code **0** on success, and write errors to **stderr** with **exit code 1** and **empty stdout**.
- Output must be deterministic given all inputs (no time-based seeds or concurrency races).
- Write thorough unit tests across packages and subcommands so `go test ./...` passes cleanly.
- Deliver all finished code, tests, and `go.mod`/`go.sum` committed or directly present on the **main local branch** in `/work` (if you use a branch or worktree, merge it back into the main local branch before finishing; do not push or open a PR).

## Complex Plane Mapping (`plane.Region`)

All escape-time fractals and Newton share rectangular complex-plane coordinate mapping `Region{XMin, XMax, YMin, YMax}` over a `width × height` grid (`row i` in `[0, height)` top-to-bottom, `col j` in `[0, width)` left-to-right):
- If `width == 1`: `cx = XMin`, else `cx = XMin + float64(j)/float64(width-1)*(XMax-XMin)`
- If `height == 1`: `cy = YMax`, else `cy = YMax - float64(i)/float64(height-1)*(YMax-YMin)`
(Always use `float64` division so row `0` is `YMax`, row `height-1` is `YMin`, col `0` is `XMin`, col `width-1` is `XMax`.)

## Subcommand Specifications

### 1. `sierpinski`
Renders a Sierpinski triangle as centered ASCII art (`size` rows, apex at top):
- **Flags:** `--size` (default `32`, `>= 1`), `--depth` (default `5`, `>= 0`), `--char` (default `"*"`, single printable rune).
- **Subdivision:** Triangular boolean grid `filled[r]` of length `r+1` for `0 <= r < size`:
  - Helper `recurse(r0, n, off, d)`:
    - If `d == 0 || n <= 1`: for `i := 0; i < n; i++`, fill `filled[r0+i][off .. off+i]` (`true`).
    - Otherwise `h := n / 2`:
      - Top: `recurse(r0, h, off, d-1)`
      - Bottom-left: `recurse(r0+h, n-h, off, d-1)`
      - Bottom-right: `recurse(r0+h, n-h, off+h, d-1)`
  - Call `recurse(0, size, 0, depth)`.
- **Formatting:** Row `r` starts with `size-1-r` leading `' '` spaces, followed by `r+1` cell glyphs (`--char` if filled else `' '`) separated by single spaces `' '` (base row width = `2*size - 1`, no trailing spaces past the rightmost cell).

### 2. Escape-Time Engine (`mandelbrot`, `julia`, `burningship`)
Shared escape-time loop (`Render`):
- Escape condition inside `step(cx, cy)`: loop `n := 0; n < maxIter; n++`; if `zr*zr + zi*zi > 4`, return `(n, true)`. If the loop completes without escaping, return `(maxIter, false)`.
- Palette selection:
  - When `--char` is **not** supplied (`!cmd.Flags().Changed("char")`): use the 10-rune gradient palette `[]rune(" .:-=+*#%@")`.
  - When `--char` **is** supplied (even `--char ""`): validate single printable rune `ch` and use 2-rune palette `[]rune{' ', ch}` (escaped points -> `' '`, in-set points -> `ch`).
- Color mapping for pixel `n`:
  - `idx := int(math.Floor(float64(n) / float64(maxIter) * float64(len(palette)-1)))` (float64 division, clamped to `[0, len(palette)-1]`).

Subcommand defaults & steps:
- **`mandelbrot`**: `--width` (`80`), `--height` (`24`), `--iterations` (`100`), `--char` (optional). Region `{XMin: -2.5, XMax: 1.0, YMin: -1.0, YMax: 1.0}`. Start `(zr, zi) = (0, 0)`, update `zr, zi = zr*zr - zi*zi + cx, 2*zr*zi + cy`.
- **`julia`**: `--width` (`80`), `--height` (`24`), `--iterations` (`100`), `--creal` (float64 default `-0.8`), `--cimag` (float64 default `0.156`), `--char` (optional). Region `{XMin: -1.5, XMax: 1.5, YMin: -1.5, YMax: 1.5}`. Start `(zr, zi) = (cx, cy)`, update `zr, zi = zr*zr - zi*zi + creal, 2*zr*zi + cimag`.
- **`burningship`**: `--width` (`80`), `--height` (`24`), `--iterations` (`100`), `--char` (optional). Region `{XMin: -2.0, XMax: 0.5, YMin: -0.5, YMax: 1.3}`. At start of `step(cx, cy)`: iterate the conjugate `cy = -cy` so the hull sits low with masts pointing upward; start `(zr, zi) = (0, 0)`, fold `a, b := math.Abs(zr), math.Abs(zi)`, update `zr, zi = a*a - b*b + cx, 2*a*b + cy`.

### 3. `newton`
Newton fractal for `p(z) = z³ - 1`:
- **Flags:** `--width` (`80`, `>= 1`), `--height` (`24`, `>= 1`), `--iterations` (`50`, `>= 1`). **`newton` has no `--char` flag.**
- **Region & algorithm:** `{XMin: -2, XMax: 2, YMin: -2, YMax: 2}`. Cube roots of unity: `(1+0i)` -> `'.'`, `(-0.5 + i*sqrt(3)/2)` -> `'+'`, `(-0.5 - i*sqrt(3)/2)` -> `'@'`. `eps = 1e-6`.
  - Initialize `z := complex(cx, cy)`, `ch := ' '`.
  - Loop `n := 0; n < iterations; n++`: check if `cmplx.Abs(z - root[k]) < 1e-6` (set `ch` and break); compute `z2 := z * z`; if `cmplx.Abs(z2) < 1e-12` break (`' '`); update `z = z - (z*z2 - 1)/(3*z2)`.

### 4. `fern`
Barnsley fern via chaos game:
- **Flags:** `--width` (`40`, `>= 1`), `--height` (`50`, `>= 1`), `--points` (`50000`, `>= 1`), `--seed` (`int64`, default `1`, any int64 allowed), `--char` (default `"*"`).
- **Algorithm:** Bounds `xmin=-2.65, xmax=2.65, ymin=0.0, ymax=10.0`. Start `(x, y) = (0.0, 0.0)`, `rng := rand.New(rand.NewSource(seed))`. Repeat `points` times:
  - `r := rng.Float64()`
  - If `r < 0.01`: `x, y = 0.0, 0.16*y`
  - Else if `r < 0.86`: `x, y = 0.85*x + 0.04*y, -0.04*x + 0.85*y + 1.6`
  - Else if `r < 0.93`: `x, y = 0.20*x - 0.26*y, 0.23*x + 0.22*y + 1.6`
  - Else: `x, y = -0.15*x + 0.28*y, 0.26*x + 0.24*y + 0.44`
  (Updates MUST use simultaneous assignment so new `y` sees old `x`.)
  - `col := int(math.Round((x - xmin) / (xmax - xmin) * float64(width-1)))`
  - `row := int(math.Round((ymax - y) / (ymax - ymin) * float64(height-1)))`
  - If `0 <= col && col < width && 0 <= row && row < height`, mark cell `(row, col)` (drop out-of-bounds points without clamping).
  - Render marked cells as `--char` and unmarked cells as `' '` (space).

## Error Handling & Validation
- Root command MUST set `SilenceUsage: true` and `SilenceErrors: true` so Cobra never prints usage or `"Error: "` prefixes. Print bare error line (`fmt.Fprintln(os.Stderr, err)`) and exit `1` with empty stdout.
- Exact validation error messages:
  - `--size`, `--width`, `--height`, `--iterations`, `--points` `< 1`: `--<flag> must be a positive integer (got <v>)`
  - `--depth` `< 0`: `--depth must be zero or a positive integer (got <v>)`
  - `--creal`, `--cimag` `NaN` or `±Inf`: `--<flag> must be a finite number`
  - `--char` not exactly 1 rune (by `utf8.RuneCountInString`) or `!unicode.IsPrint(r)`: `--char must be a single printable character` (note a single space `" "` IS printable and allowed; multi-byte printable runes like `'█'` ARE allowed; `""`, `"ab"`, `"\n"`, `"\t"` are rejected).
- Unknown subcommands, unknown flags, and invalid typed flag values also exit `1` with bare stderr and empty stdout.
