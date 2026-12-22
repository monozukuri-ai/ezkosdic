use serde::Serialize;
use std::collections::{BTreeMap, HashMap};

use crate::Diagnostic;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Value {
    Unset,
    Derived,
    Integer(i64),
    Real(f64),
    String(String),
    Enumeration(String),
    Reference(u64),
    List(Vec<Value>),
    Typed(Box<Record>),
    Binary(String),
    Other(String),
}

impl Value {
    pub fn text(&self) -> Option<&str> {
        match self {
            Value::String(s) | Value::Enumeration(s) => Some(s),
            _ => None,
        }
    }
    pub fn list(&self) -> Option<&[Value]> {
        match self {
            Value::List(items) => Some(items),
            _ => None,
        }
    }
    pub fn reference(&self) -> Option<u64> {
        match self {
            Value::Reference(id) => Some(*id),
            _ => None,
        }
    }
    pub fn number(&self) -> Option<f64> {
        match self {
            Value::Real(x) => Some(*x),
            Value::Integer(x) => Some(*x as f64),
            Value::Typed(r) if r.parameters.len() == 1 => r.parameters[0].number(),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct Record {
    pub name: String,
    pub parameters: Vec<Value>,
}

impl Record {
    pub fn string(&self, n: usize) -> Option<&str> {
        self.parameters.get(n)?.text()
    }
    pub fn id(&self, n: usize) -> Option<u64> {
        self.parameters.get(n)?.reference()
    }
    pub fn number(&self, n: usize) -> Option<f64> {
        self.parameters.get(n)?.number()
    }
    pub fn list(&self, n: usize) -> Option<&[Value]> {
        self.parameters.get(n)?.list()
    }
    pub fn ids(&self, n: usize) -> impl Iterator<Item = u64> + '_ {
        self.list(n)
            .unwrap_or(&[])
            .iter()
            .filter_map(Value::reference)
    }
}

#[derive(Debug, Serialize)]
pub struct Entity {
    pub id: u64,
    pub complex: bool,
    pub records: Vec<Record>,
    pub start: usize,
    pub end: usize,
    /// Ordered, including repeated references such as the end of a closed polyline.
    pub references: Vec<u64>,
    /// Unique incoming neighbours, in instance order.
    pub referenced_by: Vec<u64>,
}
impl Entity {
    pub fn record(&self, name: &str) -> Option<&Record> {
        self.records.iter().find(|r| r.name == name)
    }
}

#[derive(Debug, Serialize)]
pub struct Field {
    pub group: Option<String>,
    pub record: String,
    pub key: String,
    /// The preview hex is kept only in the raw header.
    pub value: Option<String>,
    pub sequence: Option<String>,
    pub user_id: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct Info {
    pub container: &'static str,
    pub member: Option<String>,
    pub stp_size: usize,
    pub trailer_size: usize,
    pub trailer_matches: Option<bool>,
    pub schema: String,
    pub version: Option<String>,
    pub library_version: Option<String>,
    pub name: Option<String>,
    pub timestamp: Option<String>,
    pub originating_system: Option<String>,
    pub encoding: &'static str,
    pub metadata: Vec<Field>,
    pub has_preview: bool,
    pub preview_size: Option<(u32, u32)>,
    pub checked: &'static str,
    pub entity_count: Option<usize>,
    pub complex_count: Option<usize>,
    pub reference_count: Option<usize>,
    pub record_counts: BTreeMap<String, usize>,
    pub diagnostics: Vec<Diagnostic>,
}

#[derive(Debug)]
pub struct Document {
    pub info: Info,
    pub header: Vec<Record>,
    pub entities: Vec<Entity>,
    pub(crate) index: HashMap<u64, usize>,
    pub(crate) stp: Vec<u8>,
    pub(crate) trailer: Vec<u8>,
    pub(crate) preview_png: Option<Vec<u8>>,
}

impl Document {
    pub fn entity(&self, id: u64) -> Option<&Entity> {
        self.index.get(&id).map(|&i| &self.entities[i])
    }
    pub fn record(&self, id: u64, name: &str) -> Option<&Record> {
        self.entity(id)?.record(name)
    }
    pub fn instances_of<'a>(
        &'a self,
        name: &'a str,
    ) -> impl Iterator<Item = (u64, &'a Record)> + 'a {
        self.entities
            .iter()
            .filter_map(move |e| e.record(name).map(|r| (e.id, r)))
    }
    pub fn stp(&self) -> &[u8] {
        &self.stp
    }
    pub fn trailer(&self) -> &[u8] {
        &self.trailer
    }
    pub fn preview_png(&self) -> Option<&[u8]> {
        self.preview_png.as_deref()
    }
    pub fn raw_entity(&self, id: u64) -> Option<&[u8]> {
        let e = self.entity(id)?;
        Some(&self.stp[e.start..e.end])
    }
}
