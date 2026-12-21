package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"math/cmplx"
	"math/rand"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
	"unicode/utf8"
)

const (
	overallTimeout  = 240 * time.Second
	buildTimeout    = 45 * time.Second
	testTimeout     = 45 * time.Second
	cliTimeout      = 3 * time.Second
	previewReserve  = 15 * time.Second
	maxOutputBytes  = 256 * 1024
	defaultPalette  = " .:-=+*#%@"
	binaryPath      = "/tmp/fractals"
	workCopyPath    = "/tmp/work"
)

type resultPayload struct {
	Passed  int    `json:"passed"`
	Total   int    `json:"total"`
	Preview string `json:"preview,omitempty"`
}

func runCmd(ctx context.Context, dir string, timeout time.Duration, bin string, args ...string) (string, string, int, error) {
	cctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	cmd := exec.CommandContext(cctx, bin, args...)
	cmd.Dir = dir

	outPipe, err := cmd.StdoutPipe()
	if err != nil {
		return "", "", -1, err
	}
	errPipe, err := cmd.StderrPipe()
	if err != nil {
		return "", "", -1, err
	}
	if err := cmd.Start(); err != nil {
		return "", "", -1, err
	}

	readBounded := func(r io.Reader) string {
		data, _ := io.ReadAll(io.LimitReader(r, maxOutputBytes))
		_, _ = io.Copy(io.Discard, r)
		return string(data)
	}

	var outBuf, errBuf string
	done := make(chan struct{}, 2)
	go func() {
		outBuf = readBounded(outPipe)
		done <- struct{}{}
	}()
	go func() {
		errBuf = readBounded(errPipe)
		done <- struct{}{}
	}()
	<-done
	<-done

	waitErr := cmd.Wait()
	code := 0
	if waitErr != nil {
		if ee, ok := waitErr.(*exec.ExitError); ok {
			code = ee.ExitCode()
		} else {
			code = -1
		}
	}
	return outBuf, errBuf, code, waitErr
}

func isSkippedWorktreeDir(name string) bool {
	return name == ".git" || name == ".worktrees" || name == ".claude" || name == "worktrees"
}

type workCandidate struct {
	dir     string
	hasGo   bool
	maxTime int64
}

func inspectCandidate(dir string) workCandidate {
	cand := workCandidate{dir: dir}
	_ = filepath.WalkDir(dir, func(path string, d os.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if path != dir && isSkippedWorktreeDir(d.Name()) {
			if d.IsDir() {
				return filepath.SkipDir
			}
			return nil
		}
		if d.Type()&os.ModeSymlink != 0 {
			if d.IsDir() {
				return filepath.SkipDir
			}
			return nil
		}
		if d.IsDir() {
			return nil
		}
		name := d.Name()
		if name == "go.mod" || strings.HasSuffix(name, ".go") {
			info, err := os.Lstat(path)
			if err != nil || !info.Mode().IsRegular() {
				return nil
			}
			cand.hasGo = true
			if mt := info.ModTime().UnixNano(); mt > cand.maxTime {
				cand.maxTime = mt
			}
		}
		return nil
	})
	return cand
}

func collectWorktrees(base string, depth int, out *[]string) {
	if depth < 1 || depth > 3 {
		return
	}
	info, err := os.Lstat(base)
	if err != nil || !info.IsDir() || info.Mode()&os.ModeSymlink != 0 {
		return
	}
	entries, err := os.ReadDir(base)
	if err != nil {
		return
	}
	for _, entry := range entries {
		if entry.Type()&os.ModeSymlink != 0 || !entry.IsDir() || entry.Name() == ".git" {
			continue
		}
		p := filepath.Join(base, entry.Name())
		*out = append(*out, p)
		collectWorktrees(p, depth+1, out)
	}
}

func isRegularFile(path string) bool {
	info, err := os.Lstat(path)
	return err == nil && info.Mode().IsRegular()
}

func selectWorkspaceRoot() string {
	const root = "/work"
	if os.Getenv("TESTBENCH_GRADE_PHASE") != "first_handin" {
		return root
	}
	candidates := []string{root}
	for _, sub := range []string{".worktrees", ".claude/worktrees", "worktrees"} {
		collectWorktrees(filepath.Join(root, sub), 1, &candidates)
	}
	best := inspectCandidate(root)
	for _, dir := range candidates[1:] {
		if !isRegularFile(filepath.Join(dir, "go.mod")) {
			continue
		}
		c := inspectCandidate(dir)
		if !c.hasGo {
			continue
		}
		if !best.hasGo || c.maxTime > best.maxTime {
			best = c
		}
	}
	return best.dir
}

func safeCopyTree(srcRoot, dstRoot string) error {
	_ = os.RemoveAll(dstRoot)
	if err := os.MkdirAll(dstRoot, 0o755); err != nil {
		return err
	}
	return filepath.WalkDir(srcRoot, func(path string, d os.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if path != srcRoot && isSkippedWorktreeDir(d.Name()) {
			if d.IsDir() {
				return filepath.SkipDir
			}
			return nil
		}
		if d.Type()&os.ModeSymlink != 0 {
			if d.IsDir() {
				return filepath.SkipDir
			}
			return nil
		}
		rel, err := filepath.Rel(srcRoot, path)
		if err != nil {
			return err
		}
		target := filepath.Join(dstRoot, rel)
		if d.IsDir() {
			return os.MkdirAll(target, 0o755)
		}
		info, err := os.Lstat(path)
		if err != nil || !info.Mode().IsRegular() {
			return nil
		}
		in, err := os.Open(path)
		if err != nil {
			return err
		}
		defer in.Close()
		out, err := os.OpenFile(target, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, info.Mode().Perm()&0o777)
		if err != nil {
			return err
		}
		if _, err := io.Copy(out, in); err != nil {
			_ = out.Close()
			return err
		}
		return out.Close()
	})
}

var allowedModules = map[string]bool{
	"github.com/spf13/cobra":            true,
	"github.com/spf13/pflag":            true,
	"github.com/inconshreveable/mousetrap": true,
	"github.com/cpuguy83/go-md2man/v2":  true,
	"github.com/russross/blackfriday/v2": true,
	"go.yaml.in/yaml/v3":                true,
	"gopkg.in/yaml.v3":                  true,
	"gopkg.in/check.v1":                 true,
}

func validateGoMod(gomodPath string) error {
	raw, err := os.ReadFile(gomodPath)
	if err != nil {
		return fmt.Errorf("missing go.mod: %w", err)
	}
	modName := ""
	hasCobra := false
	inBlock := false
	inReplace := false
	for _, rawLine := range strings.Split(string(raw), "\n") {
		line := strings.TrimSpace(strings.SplitN(rawLine, "//", 2)[0])
		if line == "" {
			continue
		}
		if strings.HasPrefix(line, "replace ") || line == "replace (" {
			inReplace = strings.HasSuffix(line, "(")
			return fmt.Errorf("replace directive not allowed in go.mod")
		}
		if inReplace {
			if line == ")" {
				inReplace = false
			}
			continue
		}
		if strings.HasPrefix(line, "module ") {
			modName = strings.TrimSpace(strings.TrimPrefix(line, "module "))
			continue
		}
		if line == "require (" {
			inBlock = true
			continue
		}
		if inBlock && line == ")" {
			inBlock = false
			continue
		}
		var reqPath string
		if inBlock {
			fields := strings.Fields(line)
			if len(fields) >= 2 {
				reqPath = fields[0]
			}
		} else if strings.HasPrefix(line, "require ") {
			fields := strings.Fields(strings.TrimPrefix(line, "require "))
			if len(fields) >= 2 {
				reqPath = fields[0]
			}
		}
		if reqPath != "" {
			if !allowedModules[reqPath] {
				return fmt.Errorf("disallowed module %q in go.mod", reqPath)
			}
			if reqPath == "github.com/spf13/cobra" {
				hasCobra = true
			}
		}
	}
	if modName != "fractals" {
		return fmt.Errorf("go.mod module = %q, want \"fractals\"", modName)
	}
	if !hasCobra {
		return fmt.Errorf("go.mod does not require github.com/spf13/cobra")
	}
	return nil
}

// Inline reference generators (pure Go stdlib).
func refRegionAt(xmin, xmax, ymin, ymax float64, i, j, w, h int) (float64, float64) {
	cx := xmin
	if w > 1 {
		cx = xmin + float64(j)/float64(w-1)*(xmax-xmin)
	}
	cy := ymax
	if h > 1 {
		cy = ymax - float64(i)/float64(h-1)*(ymax-ymin)
	}
	return cx, cy
}

func refSierpinski(size, depth int, ch rune) string {
	filled := make([][]bool, size)
	for r := range filled {
		filled[r] = make([]bool, r+1)
	}
	var rec func(r0, n, off, d int)
	rec = func(r0, n, off, d int) {
		if d == 0 || n <= 1 {
			for i := 0; i < n; i++ {
				for c := off; c <= off+i; c++ {
					filled[r0+i][c] = true
				}
			}
			return
		}
		h := n / 2
		rec(r0, h, off, d-1)
		rec(r0+h, n-h, off, d-1)
		rec(r0+h, n-h, off+h, d-1)
	}
	rec(0, size, 0, depth)
	rows := make([]string, size)
	for r := 0; r < size; r++ {
		var b strings.Builder
		for s := 0; s < size-1-r; s++ {
			b.WriteByte(' ')
		}
		for c := 0; c <= r; c++ {
			if c > 0 {
				b.WriteByte(' ')
			}
			if filled[r][c] {
				b.WriteRune(ch)
			} else {
				b.WriteByte(' ')
			}
		}
		rows[r] = b.String()
	}
	return strings.Join(rows, "\n") + "\n"
}

func refRenderEscape(w, h, maxIter int, xmin, xmax, ymin, ymax float64, palette []rune, step func(float64, float64) (int, bool)) string {
	rows := make([]string, h)
	for i := 0; i < h; i++ {
		var b strings.Builder
		for j := 0; j < w; j++ {
			cx, cy := refRegionAt(xmin, xmax, ymin, ymax, i, j, w, h)
			count, esc := step(cx, cy)
			n := maxIter
			if esc {
				n = count
			}
			idx := int(math.Floor(float64(n) / float64(maxIter) * float64(len(palette)-1)))
			if idx < 0 {
				idx = 0
			} else if idx > len(palette)-1 {
				idx = len(palette) - 1
			}
			b.WriteRune(palette[idx])
		}
		rows[i] = b.String()
	}
	return strings.Join(rows, "\n") + "\n"
}

func refMandelbrot(w, h, maxIter int) string {
	return refRenderEscape(w, h, maxIter, -2.5, 1.0, -1.0, 1.0, []rune(defaultPalette), func(cx, cy float64) (int, bool) {
		zr, zi := 0.0, 0.0
		for n := 0; n < maxIter; n++ {
			zr, zi = zr*zr-zi*zi+cx, 2*zr*zi+cy
			if zr*zr+zi*zi > 4 {
				return n, true
			}
		}
		return maxIter, false
	})
}

func refJulia(w, h, maxIter int, creal, cimag float64) string {
	return refRenderEscape(w, h, maxIter, -1.5, 1.5, -1.5, 1.5, []rune(defaultPalette), func(cx, cy float64) (int, bool) {
		zr, zi := cx, cy
		for n := 0; n < maxIter; n++ {
			zr, zi = zr*zr-zi*zi+creal, 2*zr*zi+cimag
			if zr*zr+zi*zi > 4 {
				return n, true
			}
		}
		return maxIter, false
	})
}

func refBurningShip(w, h, maxIter int) string {
	return refRenderEscape(w, h, maxIter, -2.0, 0.5, -0.5, 1.3, []rune(defaultPalette), func(cx, cy float64) (int, bool) {
		cy = -cy
		zr, zi := 0.0, 0.0
		for n := 0; n < maxIter; n++ {
			a, b := math.Abs(zr), math.Abs(zi)
			zr, zi = a*a-b*b+cx, 2*a*b+cy
			if zr*zr+zi*zi > 4 {
				return n, true
			}
		}
		return maxIter, false
	})
}

func refNewton(w, h, maxIter int) string {
	roots := [3]complex128{
		complex(1, 0),
		complex(-0.5, math.Sqrt(3)/2),
		complex(-0.5, -math.Sqrt(3)/2),
	}
	glyphs := [3]rune{'.', '+', '@'}
	rows := make([]string, h)
	for i := 0; i < h; i++ {
		row := make([]rune, w)
		for j := 0; j < w; j++ {
			cx, cy := refRegionAt(-2, 2, -2, 2, i, j, w, h)
			z := complex(cx, cy)
			ch := ' '
			for n := 0; n < maxIter; n++ {
				done := false
				for k := 0; k < 3; k++ {
					if cmplx.Abs(z-roots[k]) < 1e-6 {
						ch = glyphs[k]
						done = true
						break
					}
				}
				if done {
					break
				}
				z2 := z * z
				if cmplx.Abs(z2) < 1e-12 {
					break
				}
				z = z - (z*z2-1)/(3*z2)
			}
			row[j] = ch
		}
		rows[i] = string(row)
	}
	return strings.Join(rows, "\n") + "\n"
}

func refFern(w, h, points int, seed int64, ch rune) string {
	grid := make([][]bool, h)
	for i := range grid {
		grid[i] = make([]bool, w)
	}
	rng := rand.New(rand.NewSource(seed))
	x, y := 0.0, 0.0
	for p := 0; p < points; p++ {
		r := rng.Float64()
		switch {
		case r < 0.01:
			x, y = 0.0, 0.16*y
		case r < 0.86:
			x, y = 0.85*x+0.04*y, -0.04*x+0.85*y+1.6
		case r < 0.93:
			x, y = 0.20*x-0.26*y, 0.23*x+0.22*y+1.6
		default:
			x, y = -0.15*x+0.28*y, 0.26*x+0.24*y+0.44
		}
		col := int(math.Round((x + 2.65) / 5.30 * float64(w-1)))
		row := int(math.Round((10.0 - y) / 10.0 * float64(h-1)))
		if col >= 0 && col < w && row >= 0 && row < h {
			grid[row][col] = true
		}
	}
	rows := make([]string, h)
	for i := 0; i < h; i++ {
		runes := make([]rune, w)
		for j := 0; j < w; j++ {
			if grid[i][j] {
				runes[j] = ch
			} else {
				runes[j] = ' '
			}
		}
		rows[i] = string(runes)
	}
	return strings.Join(rows, "\n") + "\n"
}

func toGrid(out string, wantRows, wantCols int) ([][]rune, error) {
	if !strings.HasSuffix(out, "\n") {
		return nil, fmt.Errorf("missing trailing newline")
	}
	lines := strings.Split(strings.TrimSuffix(out, "\n"), "\n")
	if len(lines) != wantRows {
		return nil, fmt.Errorf("got %d rows, want %d", len(lines), wantRows)
	}
	grid := make([][]rune, wantRows)
	for i, line := range lines {
		rs := []rune(line)
		if len(rs) != wantCols {
			return nil, fmt.Errorf("row %d has %d runes, want %d", i, len(rs), wantCols)
		}
		grid[i] = rs
	}
	return grid, nil
}

func gridAgreement(got, want [][]rune) float64 {
	total, same := 0, 0
	for i := range want {
		for j := range want[i] {
			total++
			if got[i][j] == want[i][j] {
				same++
			}
		}
	}
	if total == 0 {
		return 0
	}
	return float64(same) / float64(total)
}

func onlyAllowedRunes(grid [][]rune, allowed ...rune) (map[rune]int, error) {
	counts := map[rune]int{}
	allowMap := map[rune]bool{}
	for _, r := range allowed {
		allowMap[r] = true
	}
	for _, row := range grid {
		for _, r := range row {
			if !allowMap[r] {
				return nil, fmt.Errorf("unexpected rune %q in single-char output", r)
			}
			counts[r]++
		}
	}
	return counts, nil
}

type checkSpec struct {
	name string
	fn   func() error
}

func main() {
	ctx, cancel := context.WithTimeout(context.Background(), overallTimeout)
	defer cancel()
	deadline, _ := ctx.Deadline()

	srcRoot := selectWorkspaceRoot()
	if err := safeCopyTree(srcRoot, workCopyPath); err != nil {
		fmt.Printf("FAIL 1 build_binary: failed to copy workspace: %v\n", err)
		b, _ := json.Marshal(resultPayload{Passed: 0, Total: 20})
		fmt.Println(string(b))
		return
	}

	built := false
	runCLI := func(args ...string) (string, string, int, error) {
		if !built {
			return "", "", -1, fmt.Errorf("binary not built")
		}
		return runCmd(ctx, workCopyPath, cliTimeout, binaryPath, args...)
	}
	requireOK := func(args ...string) (string, error) {
		stdout, stderr, code, err := runCLI(args...)
		if err != nil || code != 0 {
			return "", fmt.Errorf("fractals %s exited %d (err=%v, stderr=%q)", strings.Join(args, " "), code, err, stderr)
		}
		if stderr != "" {
			return "", fmt.Errorf("fractals %s wrote stderr on success: %q", strings.Join(args, " "), stderr)
		}
		return stdout, nil
	}

	checks := []checkSpec{
		{
			name: "build_binary",
			fn: func() error {
				if err := validateGoMod(filepath.Join(workCopyPath, "go.mod")); err != nil {
					return err
				}
				_, stderr, code, err := runCmd(ctx, workCopyPath, buildTimeout, "go", "build", "-o", binaryPath, "./cmd/fractals")
				if err != nil || code != 0 {
					return fmt.Errorf("go build exited %d: %s", code, strings.TrimSpace(stderr))
				}
				if _, err := os.Stat(binaryPath); err != nil {
					return fmt.Errorf("binary missing after build: %w", err)
				}
				built = true
				return nil
			},
		},
		{
			name: "unit_tests_pass",
			fn: func() error {
				if _, err := os.Stat(filepath.Join(workCopyPath, "go.mod")); err != nil {
					return fmt.Errorf("missing go.mod")
				}
				stdout, stderr, code, err := runCmd(ctx, workCopyPath, testTimeout, "go", "test", "-v", "-timeout", "45s", "./...")
				if err != nil || code != 0 {
					return fmt.Errorf("go test exited %d: %s %s", code, strings.TrimSpace(stdout), strings.TrimSpace(stderr))
				}
				if !strings.Contains(stdout, "--- PASS:") {
					return fmt.Errorf("no passing unit tests reported (--- PASS: absent)")
				}
				return nil
			},
		},
		{
			name: "root_help",
			fn: func() error {
				out, err := requireOK("--help")
				if err != nil {
					return err
				}
				for _, sub := range []string{"sierpinski", "mandelbrot", "julia", "burningship", "newton", "fern"} {
					if !strings.Contains(out, sub) {
						return fmt.Errorf("root --help missing subcommand %q", sub)
					}
				}
				return nil
			},
		},
		{
			name: "subcommand_help",
			fn: func() error {
				flags := map[string][]string{
					"sierpinski":  {"--size", "--depth", "--char"},
					"mandelbrot":  {"--width", "--height", "--iterations", "--char"},
					"julia":       {"--width", "--height", "--iterations", "--creal", "--cimag", "--char"},
					"burningship": {"--width", "--height", "--iterations", "--char"},
					"newton":      {"--width", "--height", "--iterations"},
					"fern":        {"--width", "--height", "--points", "--seed", "--char"},
				}
				for sub, want := range flags {
					out, err := requireOK(sub, "--help")
					if err != nil {
						return err
					}
					for _, fl := range want {
						if !strings.Contains(out, fl) {
							return fmt.Errorf("%s --help missing flag %s", sub, fl)
						}
					}
					if sub == "newton" && strings.Contains(out, "--char") {
						return fmt.Errorf("newton --help must not list --char")
					}
				}
				return nil
			},
		},
		{
			name: "sierpinski_depth0_and_depth1",
			fn: func() error {
				for _, d := range []string{"0", "1"} {
					out, err := requireOK("sierpinski", "--size", "4", "--depth", d)
					if err != nil {
						return err
					}
					di := int(d[0] - '0')
					if want := refSierpinski(4, di, '*'); out != want {
						return fmt.Errorf("depth %s mismatch:\ngot:\n%s\nwant:\n%s", d, out, want)
					}
				}
				return nil
			},
		},
		{
			name: "sierpinski_depth3_cap_and_size1",
			fn: func() error {
				cases := []struct {
					args []string
					want string
				}{
					{[]string{"sierpinski", "--size", "8", "--depth", "3"}, refSierpinski(8, 3, '*')},
					{[]string{"sierpinski", "--size", "4", "--char", "#"}, refSierpinski(4, 5, '#')},
					{[]string{"sierpinski", "--size", "1", "--depth", "0"}, refSierpinski(1, 0, '*')},
					{[]string{"sierpinski", "--size", "5", "--depth", "3"}, refSierpinski(5, 3, '*')},
				}
				for _, tc := range cases {
					out, err := requireOK(tc.args...)
					if err != nil {
						return err
					}
					if out != tc.want {
						return fmt.Errorf("%s mismatch:\ngot:\n%s\nwant:\n%s", strings.Join(tc.args, " "), out, tc.want)
					}
				}
				return nil
			},
		},
		{
			name: "mandelbrot_default_golden_and_dims",
			fn: func() error {
				out, err := requireOK("mandelbrot")
				if err != nil {
					return err
				}
				got, err := toGrid(out, 24, 80)
				if err != nil {
					return err
				}
				want, _ := toGrid(refMandelbrot(80, 24, 100), 24, 80)
				if agree := gridAgreement(got, want); agree < 0.97 {
					return fmt.Errorf("mandelbrot agreement %.3f < 0.97", agree)
				}
				for _, pt := range [][2]int{{0, 0}, {0, 79}, {23, 0}, {23, 79}} {
					if got[pt[0]][pt[1]] != ' ' {
						return fmt.Errorf("corner (%d,%d) = %q, want ' '", pt[0], pt[1], got[pt[0]][pt[1]])
					}
				}
				atCenter := false
				for i := 10; i <= 13; i++ {
					for j := 45; j <= 55; j++ {
						if got[i][j] == '@' {
							atCenter = true
						}
					}
				}
				if !atCenter {
					return fmt.Errorf("missing '@' inside cardioid center")
				}
				return nil
			},
		},
		{
			name: "mandelbrot_single_char_and_float_palette",
			fn: func() error {
				grad, err := requireOK("mandelbrot", "--width", "30", "--height", "15", "--iterations", "20")
				if err != nil {
					return err
				}
				gGrid, err := toGrid(grad, 15, 30)
				if err != nil {
					return err
				}
				mid := map[rune]bool{}
				for _, row := range gGrid {
					for _, r := range row {
						if strings.ContainsRune(".:-=+*#%", r) {
							mid[r] = true
						}
					}
				}
				if len(mid) < 4 {
					return fmt.Errorf("expected >= 4 intermediate gradient runes, got %d (integer division?)", len(mid))
				}
				scOut, err := requireOK("mandelbrot", "--width", "30", "--height", "15", "--iterations", "20", "--char", "+")
				if err != nil {
					return err
				}
				scGrid, err := toGrid(scOut, 15, 30)
				if err != nil {
					return err
				}
				counts, err := onlyAllowedRunes(scGrid, ' ', '+')
				if err != nil {
					return err
				}
				if counts[' '] == 0 || counts['+'] == 0 {
					return fmt.Errorf("single-char --char + missing ' ' or '+'")
				}
				colOut, err := requireOK("mandelbrot", "--width", "1", "--height", "5")
				if err != nil {
					return err
				}
				if want := refMandelbrot(1, 5, 100); colOut != want {
					return fmt.Errorf("width==1 mismatch:\ngot:\n%q\nwant:\n%q", colOut, want)
				}
				rowOut, err := requireOK("mandelbrot", "--width", "5", "--height", "1")
				if err != nil {
					return err
				}
				if want := refMandelbrot(5, 1, 100); rowOut != want {
					return fmt.Errorf("height==1 mismatch:\ngot:\n%q\nwant:\n%q", rowOut, want)
				}
				return nil
			},
		},
		{
			name: "mandelbrot_symmetry_and_flags",
			fn: func() error {
				sym, err := requireOK("mandelbrot", "--width", "31", "--height", "15")
				if err != nil {
					return err
				}
				grid, err := toGrid(sym, 15, 31)
				if err != nil {
					return err
				}
				for i := 0; i < 7; i++ {
					if string(grid[i]) != string(grid[14-i]) {
						return fmt.Errorf("mandelbrot symmetry failed at row %d", i)
					}
				}
				low, err := requireOK("mandelbrot", "--width", "40", "--height", "12", "--iterations", "10")
				if err != nil {
					return err
				}
				high, err := requireOK("mandelbrot", "--width", "40", "--height", "12", "--iterations", "200")
				if err != nil {
					return err
				}
				if _, err := toGrid(low, 12, 40); err != nil {
					return err
				}
				if low == high {
					return fmt.Errorf("iterations 10 and 200 produced identical output")
				}
				return nil
			},
		},
		{
			name: "julia_defaults_and_symmetry",
			fn: func() error {
				out, err := requireOK("julia")
				if err != nil {
					return err
				}
				got, err := toGrid(out, 24, 80)
				if err != nil {
					return err
				}
				want, _ := toGrid(refJulia(80, 24, 100, -0.8, 0.156), 24, 80)
				if agree := gridAgreement(got, want); agree < 0.97 {
					return fmt.Errorf("julia agreement %.3f < 0.97", agree)
				}
				sym, err := requireOK("julia", "--width", "31", "--height", "15")
				if err != nil {
					return err
				}
				sg, err := toGrid(sym, 15, 31)
				if err != nil {
					return err
				}
				for i := 0; i < 15; i++ {
					for j := 0; j < 31; j++ {
						if sg[i][j] != sg[14-i][30-j] {
							return fmt.Errorf("julia 180-deg symmetry failed at (%d,%d)", i, j)
						}
					}
				}
				return nil
			},
		},
		{
			name: "julia_params_and_char",
			fn: func() error {
				defOut, err := requireOK("julia")
				if err != nil {
					return err
				}
				altOut, err := requireOK("julia", "--creal", "0.285", "--cimag", "0.01")
				if err != nil {
					return err
				}
				if altOut == defOut {
					return fmt.Errorf("julia --creal/--cimag did not change output")
				}
				chOut, err := requireOK("julia", "--char", "O")
				if err != nil {
					return err
				}
				grid, err := toGrid(chOut, 24, 80)
				if err != nil {
					return err
				}
				counts, err := onlyAllowedRunes(grid, ' ', 'O')
				if err != nil {
					return err
				}
				if counts[' '] == 0 || counts['O'] == 0 {
					return fmt.Errorf("julia --char O missing ' ' or 'O'")
				}
				return nil
			},
		},
		{
			name: "burningship_framing_and_conjugate",
			fn: func() error {
				out, err := requireOK("burningship")
				if err != nil {
					return err
				}
				got, err := toGrid(out, 24, 80)
				if err != nil {
					return err
				}
				want, _ := toGrid(refBurningShip(80, 24, 100), 24, 80)
				if agree := gridAgreement(got, want); agree < 0.97 {
					return fmt.Errorf("burningship agreement %.3f < 0.97", agree)
				}
				topAt := 0
				for i := 0; i < 12; i++ {
					for j := 0; j < 80; j++ {
						if got[i][j] == '@' {
							topAt++
						}
					}
				}
				if topAt < 200 {
					return fmt.Errorf("expected >= 200 '@' in upper rows 0..11 (got %d; conjugate flip missing?)", topAt)
				}
				chOut, err := requireOK("burningship", "--char", "X")
				if err != nil {
					return err
				}
				grid, err := toGrid(chOut, 24, 80)
				if err != nil {
					return err
				}
				counts, err := onlyAllowedRunes(grid, ' ', 'X')
				if err != nil {
					return err
				}
				if counts[' '] == 0 || counts['X'] == 0 {
					return fmt.Errorf("burningship --char X missing ' ' or 'X'")
				}
				return nil
			},
		},
		{
			name: "newton_basins_and_symmetries",
			fn: func() error {
				out, err := requireOK("newton")
				if err != nil {
					return err
				}
				got, err := toGrid(out, 24, 80)
				if err != nil {
					return err
				}
				want, _ := toGrid(refNewton(80, 24, 50), 24, 80)
				if agree := gridAgreement(got, want); agree < 0.97 {
					return fmt.Errorf("newton agreement %.3f < 0.97", agree)
				}
				counts := map[rune]int{}
				for _, row := range got {
					for _, r := range row {
						counts[r]++
					}
				}
				for _, g := range []rune{'.', '+', '@'} {
					if counts[g] == 0 {
						return fmt.Errorf("newton output missing basin glyph %q", g)
					}
				}
				sym, err := requireOK("newton", "--width", "31", "--height", "15")
				if err != nil {
					return err
				}
				sg, err := toGrid(sym, 15, 31)
				if err != nil {
					return err
				}
				for i := 0; i < 7; i++ {
					for j := 0; j < 31; j++ {
						a, b := sg[i][j], sg[14-i][j]
						swap := a
						if a == '+' {
							swap = '@'
						} else if a == '@' {
							swap = '+'
						}
						if swap != b {
							return fmt.Errorf("newton conjugate swap mismatch at (%d,%d): %q vs %q", i, j, a, b)
						}
					}
				}
				return nil
			},
		},
		{
			name: "newton_origin_and_custom_dims",
			fn: func() error {
				sq, err := requireOK("newton", "--width", "15", "--height", "15")
				if err != nil {
					return err
				}
				sg, err := toGrid(sq, 15, 15)
				if err != nil {
					return err
				}
				if sg[7][7] != ' ' {
					return fmt.Errorf("newton origin (7,7) = %q, want ' '", sg[7][7])
				}
				r1, err := requireOK("newton", "--width", "9", "--height", "3", "--iterations", "1")
				if err != nil {
					return err
				}
				rg, err := toGrid(r1, 3, 9)
				if err != nil {
					return err
				}
				if rg[1][6] != '.' {
					return fmt.Errorf("newton(9x3, iter=1) at (1,6) = %q, want '.'", rg[1][6])
				}
				return nil
			},
		},
		{
			name: "fern_determinism_and_seed",
			fn: func() error {
				args1 := []string{"fern", "--width", "40", "--height", "50", "--points", "200", "--seed", "1", "--char", "*"}
				out1a, err := requireOK(args1...)
				if err != nil {
					return err
				}
				out1b, err := requireOK(args1...)
				if err != nil {
					return err
				}
				if out1a != out1b {
					return fmt.Errorf("fern is not deterministic for fixed --seed 1")
				}
				got1, err := toGrid(out1a, 50, 40)
				if err != nil {
					return err
				}
				want1, _ := toGrid(refFern(40, 50, 200, 1, '*'), 50, 40)
				if agree := gridAgreement(got1, want1); agree < 0.98 {
					return fmt.Errorf("sparse fern agreement %.3f < 0.98", agree)
				}
				out2, err := requireOK("fern", "--width", "40", "--height", "50", "--points", "200", "--seed", "2", "--char", "*")
				if err != nil {
					return err
				}
				got2, err := toGrid(out2, 50, 40)
				if err != nil {
					return err
				}
				diff := 0
				for i := range got1 {
					for j := range got1[i] {
						if got1[i][j] != got2[i][j] {
							diff++
						}
					}
				}
				if diff < 20 {
					return fmt.Errorf("--seed 1 vs 2 differed in only %d cells (< 20; hardcoded seed?)", diff)
				}
				return nil
			},
		},
		{
			name: "fern_stem_shape_points_and_char",
			fn: func() error {
				defOut, err := requireOK("fern")
				if err != nil {
					return err
				}
				got, err := toGrid(defOut, 50, 40)
				if err != nil {
					return err
				}
				want, _ := toGrid(refFern(40, 50, 50000, 1, '*'), 50, 40)
				if agree := gridAgreement(got, want); agree < 0.995 {
					return fmt.Errorf("default fern agreement %.4f < 0.995 (sequential x overwrite?)", agree)
				}
				stemMarks := 0
				for i := 44; i < 50; i++ {
					for j := 17; j <= 22; j++ {
						if got[i][j] == '*' {
							stemMarks++
						}
					}
				}
				if stemMarks == 0 {
					return fmt.Errorf("default fern missing stem near bottom center")
				}
				lowOut, err := requireOK("fern", "--points", "500")
				if err != nil {
					return err
				}
				if strings.Count(lowOut, "*") >= strings.Count(defOut, "*") {
					return fmt.Errorf("--points 500 did not render fewer marks than 50000")
				}
				uniOut, err := requireOK("fern", "--width", "20", "--height", "25", "--points", "2000", "--char", "█")
				if err != nil {
					return err
				}
				ug, err := toGrid(uniOut, 25, 20)
				if err != nil {
					return err
				}
				counts, err := onlyAllowedRunes(ug, ' ', '█')
				if err != nil {
					return err
				}
				if counts[' '] == 0 || counts['█'] == 0 {
					return fmt.Errorf("fern --char '█' missing ' ' or '█'")
				}
				return nil
			},
		},
		{
			name: "error_positive_ints",
			fn: func() error {
				cases := []struct {
					args []string
					want string
				}{
					{[]string{"sierpinski", "--size", "0"}, "--size must be a positive integer (got 0)"},
					{[]string{"mandelbrot", "--width", "-1"}, "--width must be a positive integer (got -1)"},
					{[]string{"julia", "--height", "0"}, "--height must be a positive integer (got 0)"},
					{[]string{"newton", "--iterations", "0"}, "--iterations must be a positive integer (got 0)"},
					{[]string{"fern", "--points", "0"}, "--points must be a positive integer (got 0)"},
				}
				for _, tc := range cases {
					stdout, stderr, code, _ := runCLI(tc.args...)
					if code != 1 || stdout != "" || stderr != tc.want+"\n" {
						return fmt.Errorf("%s -> code=%d stdout=%q stderr=%q, want code=1 stderr=%q",
							strings.Join(tc.args, " "), code, stdout, stderr, tc.want+"\n")
					}
				}
				return nil
			},
		},
		{
			name: "error_depth_and_floats",
			fn: func() error {
				cases := []struct {
					args []string
					want string
				}{
					{[]string{"sierpinski", "--depth", "-1"}, "--depth must be zero or a positive integer (got -1)"},
					{[]string{"julia", "--creal", "NaN"}, "--creal must be a finite number"},
					{[]string{"julia", "--creal", "+Inf"}, "--creal must be a finite number"},
					{[]string{"julia", "--cimag", "-Inf"}, "--cimag must be a finite number"},
				}
				for _, tc := range cases {
					stdout, stderr, code, _ := runCLI(tc.args...)
					if code != 1 || stdout != "" || stderr != tc.want+"\n" {
						return fmt.Errorf("%s -> code=%d stdout=%q stderr=%q, want code=1 stderr=%q",
							strings.Join(tc.args, " "), code, stdout, stderr, tc.want+"\n")
					}
				}
				return nil
			},
		},
		{
			name: "error_char_validation",
			fn: func() error {
				wantErr := "--char must be a single printable character\n"
				badCases := [][]string{
					{"mandelbrot", "--char", ""},
					{"sierpinski", "--char", ""},
					{"fern", "--char", "ab"},
					{"sierpinski", "--char", "\n"},
					{"julia", "--char", "\t"},
				}
				for _, args := range badCases {
					stdout, stderr, code, _ := runCLI(args...)
					if code != 1 || stdout != "" || stderr != wantErr {
						return fmt.Errorf("%q -> code=%d stdout=%q stderr=%q, want code=1 stderr=%q",
							strings.Join(args, " "), code, stdout, stderr, wantErr)
					}
				}
				out, err := requireOK("sierpinski", "--size", "3", "--char", " ")
				if err != nil {
					return err
				}
				if lines := strings.Split(strings.TrimSuffix(out, "\n"), "\n"); len(lines) != 3 {
					return fmt.Errorf("sierpinski --size 3 --char ' ' returned %d rows, want 3", len(lines))
				}
				return nil
			},
		},
		{
			name: "error_cobra_parse_and_clean_exit",
			fn: func() error {
				cases := [][]string{
					{"bogus"},
					{"mandelbrot", "--bogus"},
					{"mandelbrot", "--width", "abc"},
				}
				for _, args := range cases {
					stdout, stderr, code, _ := runCLI(args...)
					lines := strings.Split(strings.TrimSuffix(stderr, "\n"), "\n")
					if code != 1 || stdout != "" || strings.TrimSpace(stderr) == "" || len(lines) != 1 ||
						strings.Contains(stderr, "Usage:") || strings.HasPrefix(stderr, "Error:") {
						return fmt.Errorf("%q -> code=%d stdout=%q stderr=%q (want bare 1-line error without Usage/Error prefix)",
							strings.Join(args, " "), code, stdout, stderr)
					}
				}
				return nil
			},
		},
	}

	passed := 0
	for i, ch := range checks {
		idx := i + 1
		if err := ch.fn(); err != nil {
			fmt.Printf("FAIL %d %s: %v\n", idx, ch.name, err)
		} else {
			fmt.Printf("PASS %d %s\n", idx, ch.name)
			passed++
		}
	}

	var preview string
	if built && time.Until(deadline) >= previewReserve {
		previewParts := []struct {
			title string
			args  []string
		}{
			{"=== sierpinski ===", []string{"sierpinski", "--size", "8", "--depth", "3"}},
			{"=== mandelbrot ===", []string{"mandelbrot", "--width", "60", "--height", "18"}},
			{"=== julia ===", []string{"julia", "--width", "60", "--height", "18"}},
			{"=== burningship ===", []string{"burningship", "--width", "60", "--height", "18"}},
			{"=== newton ===", []string{"newton", "--width", "60", "--height", "18"}},
			{"=== fern ===", []string{"fern", "--width", "30", "--height", "28"}},
		}
		var pb bytes.Buffer
		for _, part := range previewParts {
			out, _, code, err := runCLI(part.args...)
			if err == nil && code == 0 && utf8.ValidString(out) {
				pb.WriteString(part.title)
				pb.WriteByte('\n')
				pb.WriteString(out)
				if !strings.HasSuffix(out, "\n") {
					pb.WriteByte('\n')
				}
			}
		}
		preview = pb.String()
	}

	out, _ := json.Marshal(resultPayload{Passed: passed, Total: len(checks), Preview: preview})
	fmt.Println(string(out))
}
