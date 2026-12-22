use super::*;
use edge::dot;

fn split(ctrl: &[Point], t: f64) -> (Vec<Point>, Vec<Point>) {
    let mut d = ctrl.to_vec();
    let n = d.len();
    let mut right = Vec::with_capacity(n);
    for i in 0..n {
        right.push(d[n - 1]);
        for j in (i + 1..n).rev() {
            d[j] = lerp(d[j - 1], d[j], t);
        }
    }
    right.reverse();
    (d, right)
}

pub(super) fn point(ctrl: &[Point], t: f64) -> Point {
    let mut d = ctrl.to_vec();
    for i in 1..d.len() {
        for j in (i..d.len()).rev() {
            d[j] = lerp(d[j - 1], d[j], t);
        }
    }
    d[ctrl.len() - 1]
}

pub(super) fn piece(ctrl: &[Point], a: f64, b: f64) -> Geometry {
    let (left, _) = split(ctrl, b);
    let (_, control_points) = split(&left, a / b);
    Geometry::Bezier {
        degree: ctrl.len() - 1,
        control_points,
    }
}

/// Multiple spans use the same clamped uniform convention as IR export.
/// Evaluate the blossom at each repeated pair of knot endpoints to get
/// the Bernstein coefficients of that span, without fitting or sampling.
pub(super) fn spans(
    ctrl: &[Point],
    degree: usize,
    budget: &mut Budget,
) -> ShapeResult<Vec<Vec<Point>>> {
    let n = ctrl.len() - degree;
    if n == 1 {
        return Ok(vec![ctrl.to_vec()]);
    }
    budget.charge(n.saturating_mul((degree + 1).pow(3)))?;
    let knot = |i: usize| (i.saturating_sub(degree).min(n)) as f64;
    let mut out = Vec::with_capacity(n);
    for span in 0..n {
        let mut points = Vec::with_capacity(degree + 1);
        for k in 0..=degree {
            let mut d = ctrl[span..=span + degree].to_vec();
            for r in 1..=degree {
                let u = if r <= degree - k { span } else { span + 1 } as f64;
                for j in (r..=degree).rev() {
                    let i = j + span;
                    let a = (u - knot(i)) / (knot(i + degree + 1 - r) - knot(i));
                    d[j] = lerp(d[j - 1], d[j], a);
                }
            }
            points.push(d[degree]);
        }
        out.push(points);
    }
    Ok(out)
}

pub(super) fn flatten(
    ctrl: &[Point],
    tol: f64,
    budget: &mut Budget,
    out: &mut Vec<Point>,
    depth: usize,
) -> ShapeResult<()> {
    budget.charge(ctrl.len().pow(2))?;
    let a = ctrl[0];
    let b = ctrl[ctrl.len() - 1];
    let d = sub(b, a);
    let q = dot(d, d);
    if ctrl[1..ctrl.len() - 1].iter().all(|&p| {
        let t = if q == 0. {
            0.
        } else {
            (dot(sub(p, a), d) / q).clamp(0., 1.)
        };
        length(sub(p, lerp(a, b, t))) <= tol
    }) {
        out.push(a);
        return Ok(());
    }
    if depth >= 32 {
        return Err(Problem::Limit);
    }
    let (l, r) = split(ctrl, 0.5);
    flatten(&l, tol, budget, out, depth + 1)?;
    flatten(&r, tol, budget, out, depth + 1)
}

fn binom(n: usize) -> Vec<f64> {
    let mut out = vec![1.];
    for i in 1..=n {
        out.push(out[i - 1] * (n + 1 - i) as f64 / i as f64);
    }
    out
}

// Express the boundary's implicit equation along a Bezier span in the
// Bernstein basis. The convex hull property discards root-free intervals.
pub(super) fn cuts(
    ctrl: &[Point],
    edge: Edge,
    ts: &mut Vec<f64>,
    budget: &mut Budget,
) -> ShapeResult<()> {
    let n = ctrl.len() - 1;
    budget.charge((n + 1).pow(2))?;
    let coeff: Vec<f64> = match edge {
        Edge::Line(a, b) => ctrl.iter().map(|p| det(sub(*p, a), sub(b, a))).collect(),
        Edge::Conic { frame, .. } => {
            let inv = frame
                .inverse()
                .ok_or(Problem::Invalid("Singular boundary"))?;
            let v: Vec<_> = ctrl
                .iter()
                .map(|p| inv.vector(sub(*p, frame.origin())))
                .collect();
            let (p, q) = (binom(n), binom(2 * n));
            let mut c = vec![-1.; 2 * n + 1];
            for i in 0..=n {
                for j in 0..=n {
                    c[i + j] += dot(v[i], v[j]) * p[i] * p[j] / q[i + j];
                }
            }
            c
        }
    };
    let mut roots = Vec::new();
    let error = 16. * f64::EPSILON * coeff.iter().copied().map(f64::abs).fold(0., f64::max);
    // A double root can split into two crossings under roundoff, even
    // when the contact is not at a subdivision endpoint. Bound |f''| by
    // its Bernstein coefficients. Between two roots distance h apart,
    // |f| <= max|f''| h^2 / 8. Merge only roundoff-sized excursions.
    let degree = (coeff.len() - 1) as f64;
    let curvature = coeff
        .windows(3)
        .map(|p| (p[0] - 2. * p[1] + p[2]).abs())
        .fold(0., f64::max)
        * degree
        * (degree - 1.);
    isolate(coeff, 0., 1., budget, &mut roots)?;
    roots.sort_unstable_by(f64::total_cmp);
    roots.dedup_by(|right, left| {
        let merge = curvature * (*right - *left).powi(2) <= 8. * error;
        if merge {
            *left = (*left + *right) / 2.;
        }
        merge
    });
    for t in roots {
        if edge.touches(point(ctrl, t)) {
            ts.push(t);
        }
    }
    Ok(())
}

fn isolate(
    mut c: Vec<f64>,
    a: f64,
    b: f64,
    budget: &mut Budget,
    roots: &mut Vec<f64>,
) -> ShapeResult<()> {
    let n = c.len();
    let pos = c.iter().any(|&x| x > 0.);
    let neg = c.iter().any(|&x| x < 0.);
    if !pos && !neg {
        return Ok(());
    }
    if c[0] == 0. {
        roots.push(a);
    }
    if c[n - 1] == 0. {
        roots.push(b);
    }
    if !pos || !neg {
        return Ok(());
    }
    let mid = (a + b) / 2.;
    if b - a < 1e-15 {
        roots.push(mid);
        return Ok(());
    }
    budget.charge(n * n)?;
    let mut r = vec![0.; n];
    for i in 0..n {
        r[n - 1 - i] = c[n - 1];
        for j in (i + 1..n).rev() {
            c[j] = (c[j - 1] + c[j]) * 0.5;
        }
    }
    isolate(c, a, mid, budget, roots)?;
    isolate(r, mid, b, budget, roots)
}
