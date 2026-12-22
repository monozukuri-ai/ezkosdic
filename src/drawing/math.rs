use crate::{Document, Record};
use serde::Serialize;

pub type Point = [f64; 2];
pub(crate) fn add(p: Point, q: Point) -> Point {
    [p[0] + q[0], p[1] + q[1]]
}
pub(crate) fn sub(p: Point, q: Point) -> Point {
    [p[0] - q[0], p[1] - q[1]]
}
pub(crate) fn mul(p: Point, s: f64) -> Point {
    [p[0] * s, p[1] * s]
}
pub(crate) fn length(p: Point) -> f64 {
    p[0].hypot(p[1])
}
pub(crate) fn angle(p: Point) -> f64 {
    p[1].atan2(p[0])
}
pub(crate) fn det(p: Point, q: Point) -> f64 {
    p[0] * q[1] - p[1] * q[0]
}
pub(crate) fn perpendicular(p: Point) -> Point {
    [-p[1], p[0]]
}
pub(crate) fn unit(p: Point) -> Option<Point> {
    let n = length(p);
    if n > 0.0 && n.is_finite() {
        Some([p[0] / n, p[1] / n])
    } else {
        None
    }
}
pub(crate) fn finite(p: Point) -> bool {
    p.into_iter().all(f64::is_finite)
}
pub(crate) fn near(p: Point, q: Point) -> bool {
    length(sub(p, q)) <= 1e-9 + length(p).max(length(q)) * 1e-13
}

#[derive(Clone, Copy, Debug, Serialize)]
pub struct Transform(pub [f64; 6]);

impl Transform {
    pub const IDENTITY: Self = Self([1., 0., 0., 1., 0., 0.]);
    pub fn frame(origin: Point, x: Point, y: Point) -> Self {
        Self([x[0], x[1], y[0], y[1], origin[0], origin[1]])
    }
    pub fn point(self, p: Point) -> Point {
        add(self.origin(), self.vector(p))
    }
    pub fn vector(self, [x, y]: Point) -> Point {
        let [a, b, c, d, _, _] = self.0;
        [a * x + c * y, b * x + d * y]
    }
    pub fn origin(self) -> Point {
        [self.0[4], self.0[5]]
    }
    pub fn x(self) -> Point {
        [self.0[0], self.0[1]]
    }
    pub fn y(self) -> Point {
        [self.0[2], self.0[3]]
    }
    pub fn then(self, outer: Self) -> Self {
        Self::frame(
            outer.point(self.origin()),
            outer.vector(self.x()),
            outer.vector(self.y()),
        )
    }
    pub fn scale(self, x: f64, y: f64) -> Self {
        Self::frame(self.origin(), mul(self.x(), x), mul(self.y(), y))
    }
    pub fn inverse(self) -> Option<Self> {
        let [a, b, c, d, _, _] = self.0;
        let k = det(self.x(), self.y());
        if k == 0.0 || !k.is_finite() {
            return None;
        }
        let mut inverse = Self([d / k, -b / k, -c / k, a / k, 0., 0.]);
        let t = inverse.vector(mul(self.origin(), -1.));
        inverse.0[4] = t[0];
        inverse.0[5] = t[1];
        inverse.is_finite().then_some(inverse)
    }
    pub fn is_finite(self) -> bool {
        self.0.into_iter().all(f64::is_finite)
    }
}

pub(crate) fn pair(r: &Record) -> Option<Point> {
    let v = r.parameters.last()?.list()?;
    (v.len() == 2).then_some(())?;
    Some([v[0].number()?, v[1].number()?])
}

impl Document {
    pub(crate) fn point(&self, id: u64) -> Option<Point> {
        pair(self.record(id, "CARTESIAN_POINT")?)
    }
    pub(crate) fn direction(&self, id: u64) -> Option<Point> {
        unit(pair(self.record(id, "DIRECTION")?)?)
    }
    pub(crate) fn axis(&self, id: u64) -> Option<Transform> {
        let axis = self.record(id, "AXIS2_PLACEMENT_2D")?;
        let point = self.point(axis.id(1)?)?;
        let x = match axis.parameters.get(2)? {
            crate::Value::Reference(id) => self.direction(*id)?,
            crate::Value::Unset => [1., 0.],
            _ => return None,
        };
        Some(Transform::frame(point, x, perpendicular(x)))
    }
    pub(crate) fn planar_box(&self, id: u64) -> Option<(Point, Transform)> {
        let b = self.record(id, "PLANAR_BOX")?;
        Some(([b.number(1)?, b.number(2)?], self.axis(b.id(3)?)?))
    }
    pub(crate) fn symbol_transform(&self, origin: u64, target: u64) -> Option<Transform> {
        let origin = self
            .planar_box(origin)
            .map(|b| b.1)
            .or_else(|| self.axis(origin))?;
        if let Some(axis) = self.axis(target) {
            let matrix = origin.inverse()?.then(axis);
            return matrix.is_finite().then_some(matrix);
        }
        let target = self.record(target, "SYMBOL_TARGET")?;
        let (sx, sy) = (target.number(2)?, target.number(3)?);
        if sx == 0. || sy == 0. {
            return None;
        }
        let placement = self.axis(target.id(1)?)?.scale(sx, sy);
        let matrix = origin.inverse()?.then(placement);
        matrix.is_finite().then_some(matrix)
    }
}
