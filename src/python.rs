use crate::{Document, Encoding, Error, Options, MAX_ENTITIES, MAX_FILE_BYTES, MAX_TOKENS};
use pyo3::{
    exceptions::{PyKeyError, PyValueError},
    prelude::*,
    types::PyBytes,
};
use pythonize::pythonize;

pyo3::create_exception!(_core, ParseError, PyValueError);

fn error(err: Error) -> PyErr {
    ParseError::new_err(err.to_string())
}

fn options(strict: bool, preview: bool, encoding: &str) -> PyResult<Options> {
    let encoding = match encoding.to_ascii_lowercase().as_str() {
        "auto" => Encoding::Auto,
        "utf-8" | "utf8" => Encoding::Utf8,
        "cp949" | "euc-kr" | "euc_kr" => Encoding::Cp949,
        _ => {
            return Err(PyValueError::new_err(
                "encoding must be auto, utf-8 or cp949",
            ))
        }
    };
    Ok(Options {
        strict,
        preview,
        encoding,
    })
}

fn input(data: &[u8]) -> PyResult<Vec<u8>> {
    if data.len() > MAX_FILE_BYTES {
        return Err(error(Error::Limit("input size")));
    }
    Ok(data.to_vec())
}

#[pyfunction]
fn inspect_bytes<'py>(
    py: Python<'py>,
    data: &[u8],
    strict: bool,
    preview: bool,
    encoding: &str,
) -> PyResult<Bound<'py, PyAny>> {
    let options = options(strict, preview, encoding)?;
    let data = input(data)?;
    let info = py
        .detach(move || crate::inspect(data, options))
        .map_err(error)?;
    Ok(pythonize(py, &info)?)
}

#[pyfunction]
fn parse_bytes(
    py: Python<'_>,
    data: &[u8],
    strict: bool,
    preview: bool,
    encoding: &str,
) -> PyResult<NativeDocument> {
    let options = options(strict, preview, encoding)?;
    let data = input(data)?;
    py.detach(move || crate::parse(data, options))
        .map(NativeDocument)
        .map_err(error)
}

#[pyclass(frozen, module = "ezkosdic._core")]
struct NativeDocument(Document);

#[pymethods]
impl NativeDocument {
    #[pyo3(signature = (sheet_id, view_id, include_hidden, local_coordinates, paper=false, clip=true, clip_tolerance=None, layout=false, stroke_mode="centerline"))]
    #[allow(clippy::too_many_arguments)]
    fn drawing<'py>(
        &self,
        py: Python<'py>,
        sheet_id: Option<u64>,
        view_id: Option<u64>,
        include_hidden: bool,
        local_coordinates: bool,
        paper: bool,
        clip: bool,
        clip_tolerance: Option<f64>,
        layout: bool,
        stroke_mode: &str,
    ) -> PyResult<Bound<'py, PyAny>> {
        let options = crate::drawing::DrawingOptions {
            sheet_id,
            view_id,
            include_hidden,
            local_coordinates,
            space: if paper {
                crate::drawing::Space::Paper
            } else {
                crate::drawing::Space::Model
            },
            no_clip: !clip,
            clip_tolerance,
            layout,
            stroke_mode: match stroke_mode {
                "centerline" => crate::drawing::StrokeMode::Centerline,
                "mask" => crate::drawing::StrokeMode::Mask,
                "outline" => crate::drawing::StrokeMode::Outline,
                _ => {
                    return Err(PyValueError::new_err(
                        "stroke_mode must be 'centerline', 'mask' or 'outline'",
                    ))
                }
            },
        };
        let drawing = py.detach(|| self.0.to_drawing(options)).map_err(error)?;
        Ok(pythonize(py, &drawing)?)
    }
    #[pyo3(signature = (sheet_id, view_id))]
    fn viewer_drawing<'py>(
        &self,
        py: Python<'py>,
        sheet_id: Option<u64>,
        view_id: Option<u64>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let drawing = py
            .detach(|| self.0.to_viewer_drawing(sheet_id, view_id))
            .map_err(error)?;
        Ok(pythonize(py, &drawing)?)
    }
    fn info<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        Ok(pythonize(py, &self.0.info)?)
    }

    fn header<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        Ok(pythonize(py, &self.0.header)?)
    }

    fn ids(&self, name: Option<&str>) -> Vec<u64> {
        if let Some(name) = name {
            self.0
                .instances_of(&name.to_ascii_uppercase())
                .map(|(id, _)| id)
                .collect()
        } else {
            self.0.entities.iter().map(|e| e.id).collect()
        }
    }

    fn entity<'py>(&self, py: Python<'py>, id: u64) -> PyResult<Bound<'py, PyAny>> {
        let entity = self.0.entity(id).ok_or_else(|| PyKeyError::new_err(id))?;
        Ok(pythonize(py, entity)?)
    }

    fn raw_entity<'py>(&self, py: Python<'py>, id: u64) -> PyResult<Bound<'py, PyBytes>> {
        let raw = self
            .0
            .raw_entity(id)
            .ok_or_else(|| PyKeyError::new_err(id))?;
        Ok(PyBytes::new(py, raw))
    }

    fn stp<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new(py, self.0.stp())
    }
    fn trailer<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new(py, self.0.trailer())
    }
    fn preview_png<'py>(&self, py: Python<'py>) -> Option<Bound<'py, PyBytes>> {
        self.0.preview_png().map(|png| PyBytes::new(py, png))
    }
}

#[pymodule]
fn _core(py: Python<'_>, m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MAX_FILE_BYTES", MAX_FILE_BYTES)?;
    m.add("MAX_ENTITIES", MAX_ENTITIES)?;
    m.add("MAX_TOKENS", MAX_TOKENS)?;
    m.add("ParseError", py.get_type::<ParseError>())?;
    m.add_class::<NativeDocument>()?;
    m.add_function(wrap_pyfunction!(parse_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(inspect_bytes, m)?)?;
    Ok(())
}
