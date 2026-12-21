package plane

import "testing"

func TestAtCornersAndMidpoint(t *testing.T) {
	r := Region{XMin: -2, XMax: 2, YMin: -2, YMax: 2}
	const w, h = 5, 5

	cases := []struct {
		name           string
		i, j           int
		wantCx, wantCy float64
	}{
		{"top-left maps to (XMin, YMax)", 0, 0, -2, 2},
		{"bottom-left maps to (XMin, YMin)", 4, 0, -2, -2},
		{"top-right maps to (XMax, YMax)", 0, 4, 2, 2},
		{"interior midpoint maps to origin", 2, 2, 0, 0},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			cx, cy := r.At(c.i, c.j, w, h)
			if cx != c.wantCx || cy != c.wantCy {
				t.Errorf("At(%d, %d, %d, %d) = (%v, %v), want (%v, %v)",
					c.i, c.j, w, h, cx, cy, c.wantCx, c.wantCy)
			}
		})
	}
}

func TestAtSingleColumnPinsXMin(t *testing.T) {
	r := Region{XMin: -2, XMax: 2, YMin: -2, YMax: 2}
	cx, cy := r.At(2, 0, 1, 5)
	if cx != -2 {
		t.Errorf("width==1: cx = %v, want -2 (XMin)", cx)
	}
	if cy != 0 {
		t.Errorf("width==1: cy = %v, want 0", cy)
	}
}

func TestAtSingleRowPinsYMax(t *testing.T) {
	r := Region{XMin: -2, XMax: 2, YMin: -2, YMax: 2}
	cx, cy := r.At(0, 2, 5, 1)
	if cx != 0 {
		t.Errorf("height==1: cx = %v, want 0", cx)
	}
	if cy != 2 {
		t.Errorf("height==1: cy = %v, want 2 (YMax)", cy)
	}
}
