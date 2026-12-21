package newton

import (
	"math"
	"math/cmplx"

	"fractals/internal/plane"
)

// Generate renders the Newton fractal for p(z) = z^3 - 1. Each pixel is a
// start point iterated by Newton's method; its glyph is chosen by which cube
// root of unity it converges to, producing distinct interlocking basins.
// Points that never converge (notably the origin, where p'(z) = 0) render as
// a background space.
func Generate(width, height, iterations int) []string {
	region := plane.Region{XMin: -2, XMax: 2, YMin: -2, YMax: 2}
	roots := [3]complex128{
		complex(1, 0),
		complex(-0.5, math.Sqrt(3)/2),
		complex(-0.5, -math.Sqrt(3)/2),
	}
	glyphs := [3]rune{'.', '+', '@'}
	const eps = 1e-6

	rows := make([]string, height)
	for i := 0; i < height; i++ {
		row := make([]rune, width)
		for j := 0; j < width; j++ {
			cx, cy := region.At(i, j, width, height)
			z := complex(cx, cy)
			ch := ' '
			for n := 0; n < iterations; n++ {
				converged := false
				for k := 0; k < 3; k++ {
					if cmplx.Abs(z-roots[k]) < eps {
						ch = glyphs[k]
						converged = true
						break
					}
				}
				if converged {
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
	return rows
}
