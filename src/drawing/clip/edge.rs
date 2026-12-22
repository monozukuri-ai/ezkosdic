//! Analytic intersections in paper coordinates. An affine conic is a
//! transformed unit circle, including after a non-uniform block insertion.
use super::*;
use std::f64::consts::{PI, TAU};

pub(super) fn dot(a: Point, b: Point) -> f64 {
    a[0] * b[0] + a[1] * b[1]
}

#[derive(Debug, Clone, Copy)]
pub(super) enum Edge {
    Line(Point, Point),
    Conic {
        frame: Transform,
        start: f64,
        sweep: f64,
        circular: bool,
    },
}

impl Edge {
    pub(super) fn curve(g: &Geometry) -> Option<Self> {
        Some(match *g {
            Geometry::Line { start, end } => Self::Line(start, end),
            Geometry::Circle { center, radius } => Self::circle(center, radius, 0., TAU),
            Geometry::Arc {
                center,
                radius,
                start_angle,
                sweep,
            } => Self::circle(center, radius, start_angle, sweep),
            Geometry::Ellipse {
                center,
                axis_x,
                axis_y,
                start_param,
                sweep,
            } => Self::Conic {
                frame: Transform::frame(center, axis_x, axis_y),
                start: start_param,
                sweep,
                circular: false,
            },
            _ => return None,
        })
    }

    fn circle(center: Point, r: f64, start: f64, sweep: f64) -> Self {
        Self::Conic {
            frame: Transform::frame(center, [r, 0.], [0., r]),
            start,
            sweep,
            circular: true,
        }
    }

    pub(super) fn full(self) -> bool {
        matches!(self,Self::Conic{sweep,..} if sweep.abs()==TAU)
    }

    pub(super) fn point(self, t: f64) -> Point {
        match self {
            Self::Line(a, b) => lerp(a, b, t),
            Self::Conic {
                frame,
                start,
                sweep,
                ..
            } => {
                let u = start + sweep * t;
                frame.point([u.cos(), u.sin()])
            }
        }
    }

    pub(super) fn subcurve(self, a: f64, b: f64) -> Geometry {
        match self {
            Self::Line(..) => Geometry::Line {
                start: self.point(a),
                end: self.point(b),
            },
            Self::Conic {
                frame,
                start,
                sweep,
                circular,
            } => {
                let center = frame.origin();
                let t = (start + a * sweep).rem_euclid(TAU);
                let sweep = (b - a) * sweep;
                if circular && sweep.abs() == TAU {
                    Geometry::Circle {
                        center,
                        radius: frame.x()[0],
                    }
                } else if circular {
                    Geometry::Arc {
                        center,
                        radius: frame.x()[0],
                        start_angle: t,
                        sweep,
                    }
                } else {
                    Geometry::Ellipse {
                        center,
                        axis_x: frame.x(),
                        axis_y: frame.y(),
                        start_param: t,
                        sweep,
                    }
                }
            }
        }
    }

    pub(super) fn param(self, p: Point) -> Option<f64> {
        match self {
            Self::Line(a, b) => {
                let d = sub(b, a);
                let t = dot(sub(p, a), d) / dot(d, d);
                in_range(t).then(|| t.clamp(0., 1.))
            }
            Self::Conic {
                frame,
                start,
                sweep,
                ..
            } => {
                let phi = angle(frame.inverse()?.vector(sub(p, frame.origin())));
                let t = ((phi - start) * sweep.signum()).rem_euclid(TAU);
                if t > TAU - EPS {
                    return Some(0.);
                }
                (t <= sweep.abs() + EPS).then(|| (t / sweep.abs()).min(1.))
            }
        }
    }

    pub(super) fn touches(self, p: Point) -> bool {
        self.param(p).is_some_and(|t| near(self.point(t), p))
    }

    // Crossing count for a ray to the right. Apply the half-open vertex
    // rule to each monotonic arc so tangencies contribute even parity.
    pub(super) fn crosses(self, p: Point) -> bool {
        match self {
            Self::Line([x, y], [u, v]) => {
                (y > p[1]) != (v > p[1]) && p[0] < x + (u - x) * ((p[1] - y) / (v - y))
            }
            Self::Conic {
                frame,
                start,
                sweep,
                ..
            } => {
                let x = frame.x()[1];
                let y = frame.y()[1];
                let h = (p[1] - frame.origin()[1]) / x.hypot(y);
                if h.abs() > 1. {
                    return false;
                }
                let phase = y.atan2(x);
                let delta = h.clamp(-1., 1.).acos();
                if delta == 0. {
                    return false;
                }
                if delta == PI {
                    // At the minimum an interior tangency contributes a
                    // pair of crossings. At an endpoint only the one
                    // adjacent arc lies above the ray. The next segment
                    // decides whether the vertex is a crossing or a touch.
                    let t = phase + PI;
                    let at_minimum = |angle: f64| {
                        let offset = (angle - t).rem_euclid(TAU);
                        offset.min(TAU - offset) < EPS
                    };
                    return (at_minimum(start) != at_minimum(start + sweep))
                        && frame.point([t.cos(), t.sin()])[0] > p[0];
                }
                let mut odd = false;
                for t in [phase - delta, phase + delta] {
                    let a = ((t - start) * sweep.signum()).rem_euclid(TAU);
                    let rising = (y * t.cos() - x * t.sin()) * sweep > 0.;
                    let valid = self.full()
                        || if !(EPS..=TAU - EPS).contains(&a) {
                            rising
                        } else if (a - sweep.abs()).abs() < EPS {
                            !rising
                        } else {
                            a < sweep.abs()
                        };
                    if valid && frame.point([t.cos(), t.sin()])[0] > p[0] {
                        odd = !odd;
                    }
                }
                odd
            }
        }
    }

    pub(super) fn cuts(self, other: Self, ts: &mut Vec<f64>) {
        match (self, other) {
            (Self::Line(a, b), Self::Line(c, d)) => {
                let u = sub(b, a);
                let v = sub(d, c);
                let k = det(u, v);
                if k.abs() <= 1e-14 * length(u) * length(v) {
                    for p in [c, d] {
                        if let Some(t) = self.param(p) {
                            if near(p, self.point(t)) {
                                ts.push(t)
                            }
                        }
                    }
                } else if in_range(det(sub(c, a), u) / k) {
                    ts.push(det(sub(c, a), v) / k);
                }
            }
            (Self::Line(a, b), Self::Conic { frame, .. })
            | (Self::Conic { frame, .. }, Self::Line(a, b)) => {
                let Some(inv) = frame.inverse() else { return };
                let line = Self::Line(a, b);
                let c = inv.vector(sub(a, frame.origin()));
                let v = inv.vector(sub(b, a));
                let q = dot(v, v);
                if q == 0. {
                    return;
                }
                let center = -dot(c, v) / q;
                // In unit-circle coordinates the determinant gives the
                // signed distance times |v|. Treat a roundoff-sized gap
                // as a single cut at tangency.
                let distance = det(c, v).abs();
                let speed = q.sqrt();
                let error =
                    16. * f64::EPSILON * (speed + (c[0] * v[1]).abs() + (c[1] * v[0]).abs());
                let gap = speed - distance;
                if gap < -error {
                    return;
                }
                let half = if gap <= error {
                    0.
                } else {
                    (gap * (speed + distance)).sqrt() / q
                };
                for t in [center - half, center + half] {
                    if in_range(t) {
                        let p = line.point(t);
                        if other.param(p).is_some() {
                            if let Some(t) = self.param(p) {
                                ts.push(t);
                            }
                        }
                    }
                }
            }
            (Self::Conic { frame: f, .. }, Self::Conic { frame: g, .. }) => {
                let Some(inv) = g.inverse() else { return };
                let tr = f.then(inv);
                let c = inv.vector(sub(f.origin(), g.origin()));
                // tan(t/2) maps each half turn to [-1,1]. This avoids
                // ill-conditioned roots at infinity at t=pi.
                for direction in [1., -1.] {
                    let x = mul(tr.x(), direction);
                    let y = mul(tr.y(), direction);
                    let a = add(c, x);
                    let b = mul(y, 2.);
                    let d = sub(c, x);
                    let coeff = [
                        dot(a, a) - 1.,
                        2. * dot(a, b),
                        dot(b, b) + 2. * dot(a, d) - 2.,
                        2. * dot(b, d),
                        dot(d, d) - 1.,
                    ];
                    for root in roots(&coeff) {
                        let theta = 2. * root.atan();
                        let p = f.point(mul([theta.cos(), theta.sin()], direction));
                        if other.param(p).is_some() {
                            if let Some(t) = self.param(p) {
                                ts.push(t);
                            }
                        }
                    }
                }
                // Include limits of any overlapping arcs on the same conic.
                for p in [other.point(0.), other.point(1.)] {
                    if self.touches(p) {
                        ts.extend(self.param(p));
                    }
                }
            }
        }
    }

    pub(super) fn sample_count(self, tol: f64) -> usize {
        match self {
            Self::Line(..) => 1,
            Self::Conic { frame, sweep, .. } => {
                let r = length(frame.x()).hypot(length(frame.y()));
                // ||p''|| bounds linear interpolation error by r*h^2/8.
                (sweep.abs() * (r / (8. * tol)).sqrt())
                    .ceil()
                    .max((sweep.abs() / (PI / 4.)).ceil()) as usize
            }
        }
    }

    pub(super) fn flatten(
        self,
        tol: f64,
        budget: &mut Budget,
        points: &mut Vec<Point>,
    ) -> ShapeResult<()> {
        let count = self.sample_count(tol);
        if count > 65536 {
            return Err(Problem::Limit);
        }
        budget.charge(count)?;
        points.extend((0..count).map(|i| self.point(i as f64 / count as f64)));
        Ok(())
    }
}

// Isolate all real roots of a polynomial of degree at most four on
// [-1,1] by partitioning at its stationary points.
fn roots(coeff: &[f64]) -> Vec<f64> {
    let degree = coeff.len() - 1;
    if degree == 1 {
        let r = -coeff[0] / coeff[1];
        return if (-1.0..=1.0).contains(&r) {
            vec![r]
        } else {
            vec![]
        };
    }
    let scale = coeff.iter().copied().map(f64::abs).fold(0., f64::max);
    if scale < 1e-14 {
        return vec![];
    }
    if coeff[degree].abs() < scale * 1e-15 {
        return roots(&coeff[..degree]);
    }
    let derivative: Vec<_> = coeff
        .iter()
        .enumerate()
        .skip(1)
        .map(|(i, x)| *x * i as f64)
        .collect();
    let mut dividers = vec![-1.];
    dividers.extend(roots(&derivative));
    dividers.push(1.);
    let value = |t: f64| coeff.iter().rev().fold(0., |v, c| v * t + c);
    let zero = 32. * f64::EPSILON * scale;
    let mut result = Vec::new();
    for pair in dividers.windows(2) {
        let (mut a, mut b) = (pair[0], pair[1]);
        let v = value(a);
        // A stationary point on the boundary is a multiple root.
        // Searching on either side of its rounded residual creates
        // two extra intersections and a spurious short arc.
        let w = value(b);
        if v.abs() <= zero {
            result.push(a);
        } else if w.abs() > zero && v * w < 0. {
            for _ in 0..55 {
                let m = (a + b) / 2.;
                if value(m) * v > 0. {
                    a = m;
                } else {
                    b = m;
                }
            }
            result.push((a + b) / 2.);
        }
    }
    if value(1.).abs() <= zero {
        result.push(1.)
    }
    result
}
