package escapetime

import (
	"math"

	"fractals/internal/plane"
)

// BurningShip renders the Burning Ship fractal. It iterates the conjugate
// pixel (cy negated) so the hull sits low with masts pointing up.
func BurningShip(width, height, iterations int, palette []rune) []string {
	region := plane.Region{XMin: -2.0, XMax: 0.5, YMin: -0.5, YMax: 1.3}
	step := func(cx, cy float64) (int, bool) {
		cy = -cy
		zr, zi := 0.0, 0.0
		for n := 0; n < iterations; n++ {
			a, b := math.Abs(zr), math.Abs(zi)
			zr, zi = a*a-b*b+cx, 2*a*b+cy
			if zr*zr+zi*zi > 4 {
				return n, true
			}
		}
		return iterations, false
	}
	return Render(width, height, iterations, region, palette, step)
}
