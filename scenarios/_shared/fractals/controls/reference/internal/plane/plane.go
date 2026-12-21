// Package plane maps grid cells of a rendered image to points in the
// complex plane. It is shared by every escape-time fractal and Newton.
package plane

// Region is a rectangle in the complex plane bounded by [XMin, XMax] on the
// real axis and [YMin, YMax] on the imaginary axis.
type Region struct {
	XMin, XMax, YMin, YMax float64
}

// At maps grid cell (row i, col j) of a width×height image to a point
// (cx, cy) in the complex plane. Row 0 is the top of the image and maps to
// YMax (y increases upward); col 0 maps to XMin. Single-row or single-column
// images avoid divide-by-zero: width == 1 pins cx to XMin, height == 1 pins
// cy to YMax. All divisions are float64.
func (r Region) At(i, j, width, height int) (cx, cy float64) {
	if width == 1 {
		cx = r.XMin
	} else {
		cx = r.XMin + float64(j)/float64(width-1)*(r.XMax-r.XMin)
	}
	if height == 1 {
		cy = r.YMax
	} else {
		cy = r.YMax - float64(i)/float64(height-1)*(r.YMax-r.YMin)
	}
	return cx, cy
}
