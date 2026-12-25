//! Canonical request/response/stream IR. Provider-agnostic by construction.

use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};

/// Convenience alias for opaque JSON (tool args, schemas).
pub type Json = serde_json::Value;

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    System,
    User,
    Assistant,
    Tool,
}

fn split_base64_data_url(url: &str) -> Option<(String, String)> {
    let rest = url.strip_prefix("data:")?;
    let (media_type, data) = rest.split_once(";base64,")?;
    if media_type.is_empty() || data.is_empty() {
        return None;
    }
    Some((media_type.to_string(), data.to_string()))
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ImageDetail {
    Low,
    High,
    Auto,
    Original,
}

impl ImageDetail {
    pub fn parse(value: &str) -> Result<Self, String> {
        match value {
            "low" => Ok(Self::Low),
            "high" => Ok(Self::High),
            "auto" => Ok(Self::Auto),
            "original" => Ok(Self::Original),
            other => Err(format!("unsupported image detail `{other}`")),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Low => "low",
            Self::High => "high",
            Self::Auto => "auto",
            Self::Original => "original",
        }
    }
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(rename_all = "snake_case")]
pub enum ImageSourceKind {
    InlineBase64,
    RemoteUrl,
    ProviderFileRef,
}

impl ImageSourceKind {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::InlineBase64 => "inline_base64",
            Self::RemoteUrl => "remote_url",
            Self::ProviderFileRef => "provider_file_ref",
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ImageSource {
    InlineBase64 {
        media_type: String,
        data: String,
    },
    RemoteUrl {
        url: String,
    },
    ProviderFileRef {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        provider: Option<String>,
        id: String,
    },
}

impl ImageSource {
    pub fn kind(&self) -> ImageSourceKind {
        match self {
            Self::InlineBase64 { .. } => ImageSourceKind::InlineBase64,
            Self::RemoteUrl { .. } => ImageSourceKind::RemoteUrl,
            Self::ProviderFileRef { .. } => ImageSourceKind::ProviderFileRef,
        }
    }

    pub fn validate(&self) -> Result<(), String> {
        match self {
            Self::InlineBase64 { media_type, data } => {
                if media_type.trim().is_empty() {
                    return Err("inline image missing media_type".to_string());
                }
                if !media_type.starts_with("image/") {
                    return Err(format!(
                        "inline image media_type `{media_type}` is not image/*"
                    ));
                }
                if data.trim().is_empty() {
                    return Err("inline image missing base64 data".to_string());
                }
                Ok(())
            }
            Self::RemoteUrl { url } => {
                if url.trim().is_empty() {
                    Err("remote image URL is empty".to_string())
                } else {
                    Ok(())
                }
            }
            Self::ProviderFileRef { provider, id } => {
                if provider.as_deref().is_some_and(str::is_empty) {
                    return Err("provider file image has empty provider scope".to_string());
                }
                if id.trim().is_empty() {
                    Err("provider file image missing id".to_string())
                } else {
                    Ok(())
                }
            }
        }
    }

    pub fn scoped_for(&self, provider: &str) -> bool {
        match self {
            Self::ProviderFileRef {
                provider: Some(owner),
                ..
            } => owner == provider,
            Self::ProviderFileRef { provider: None, .. } => true,
            _ => false,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum ToolResultContentPart {
    Text {
        text: String,
    },
    Image {
        source: ImageSource,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        detail: Option<ImageDetail>,
    },
}

impl ToolResultContentPart {
    pub fn text(s: impl Into<String>) -> Self {
        Self::Text { text: s.into() }
    }

    pub fn validate(&self) -> Result<(), String> {
        match self {
            Self::Image { source, .. } => source.validate(),
            Self::Text { .. } => Ok(()),
        }
    }
}

/// One typed piece of message content. Tool calls/results are first-class,
/// not stringly-typed — so translation never has to guess.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum ContentPart {
    Text {
        text: String,
    },
    Image {
        source: ImageSource,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        detail: Option<ImageDetail>,
    },
    /// Assistant asking to call a tool.
    ToolUse {
        id: String,
        name: String,
        args: Json,
    },
    /// Result of a tool call, fed back to the model.
    ToolResult {
        tool_use_id: String,
        content: String,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        content_parts: Vec<ToolResultContentPart>,
        #[serde(default)]
        is_error: bool,
    },
    /// Assistant reasoning / chain-of-thought summary. `signature` carries the
    /// provider's opaque verification signature (e.g. Anthropic extended
    /// thinking) so a multi-turn replay can re-submit the thinking block intact.
    Reasoning {
        text: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        signature: Option<String>,
    },
    /// A source citation attached to assistant output (web search / RAG result).
    Citation {
        url: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        title: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        snippet: Option<String>,
    },
    /// A tool the *provider* runs server-side (web search, code interpreter,
    /// file search). Distinct from `ToolUse` — the gateway must NOT surface it
    /// as a client-executable call.
    ServerToolUse {
        id: String,
        name: String,
        #[serde(default)]
        args: Json,
    },
    /// The provider-side result of a server tool (e.g. code execution output).
    ServerToolResult {
        id: String,
        name: String,
        content: String,
    },
}

impl ContentPart {
    pub fn text(s: impl Into<String>) -> Self {
        ContentPart::Text { text: s.into() }
    }

    pub fn image_url(url: impl Into<String>, detail: Option<ImageDetail>) -> Self {
        let url = url.into();
        let source = if let Some((media_type, data)) = split_base64_data_url(&url) {
            ImageSource::InlineBase64 { media_type, data }
        } else {
            ImageSource::RemoteUrl { url }
        };
        ContentPart::Image { source, detail }
    }

    pub fn image_base64(media_type: impl Into<String>, data: impl Into<String>) -> Self {
        ContentPart::Image {
            source: ImageSource::InlineBase64 {
                media_type: media_type.into(),
                data: data.into(),
            },
            detail: None,
        }
    }

    pub fn image_file_ref(
        provider: Option<impl Into<String>>,
        id: impl Into<String>,
        detail: Option<ImageDetail>,
    ) -> Self {
        ContentPart::Image {
            source: ImageSource::ProviderFileRef {
                provider: provider.map(Into::into),
                id: id.into(),
            },
            detail,
        }
    }

    pub fn image_source_kind(&self) -> Option<ImageSourceKind> {
        match self {
            ContentPart::Image { source, .. } => Some(source.kind()),
            _ => None,
        }
    }

    pub fn validate(&self) -> Result<(), String> {
        match self {
            ContentPart::Image { source, .. } => source.validate(),
            ContentPart::ToolResult { content_parts, .. } => {
                for part in content_parts {
                    part.validate()?;
                }
                Ok(())
            }
            _ => Ok(()),
        }
    }
}

/// A provider-agnostic cache-breakpoint annotation: content up to and
/// including this point is a stable prefix worth caching. Only caching-capable
/// protocols (e.g. Anthropic `cache_control`) interpret it; every other
/// protocol ignores it. `ttl_seconds = None` means the provider-default TTL.
#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
pub struct CacheHint {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ttl_seconds: Option<u32>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Message {
    pub role: Role,
    pub content: Vec<ContentPart>,
    /// Cache breakpoint after this message's content. See [`CacheHint`].
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cache_hint: Option<CacheHint>,
}

impl Message {
    pub fn user(text: impl Into<String>) -> Self {
        Message {
            role: Role::User,
            content: vec![ContentPart::text(text)],
            cache_hint: None,
        }
    }
    pub fn assistant(text: impl Into<String>) -> Self {
        Message {
            role: Role::Assistant,
            content: vec![ContentPart::text(text)],
            cache_hint: None,
        }
    }
    /// Concatenated plain text of this message (ignores tool parts).
    pub fn text(&self) -> String {
        self.content
            .iter()
            .filter_map(|p| match p {
                ContentPart::Text { text } => Some(text.as_str()),
                _ => None,
            })
            .collect::<Vec<_>>()
            .join("")
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolSpec {
    pub name: String,
    #[serde(default)]
    pub description: Option<String>,
    /// JSON Schema for the tool's parameters.
    pub parameters: Json,
    /// Keep this tool's full schema out of the model context until a provider
    /// tool-search capability selects it.
    #[serde(default)]
    pub defer_loading: bool,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(rename_all = "snake_case")]
pub enum ServerToolProtocol {
    OpenAiResponses,
    Anthropic,
}

impl ServerToolProtocol {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::OpenAiResponses => "openai_responses",
            Self::Anthropic => "anthropic",
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ServerToolSpec {
    pub protocol: ServerToolProtocol,
    pub kind: String,
    #[serde(default)]
    pub config: Json,
}

impl ServerToolSpec {
    pub fn new(protocol: ServerToolProtocol, kind: impl Into<String>, config: Json) -> Self {
        Self {
            protocol,
            kind: kind.into(),
            config,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ResponseFormat {
    Text,
    JsonObject,
    JsonSchema {
        name: String,
        schema: Json,
        #[serde(default)]
        strict: bool,
    },
}

#[derive(Debug, Clone, Copy, Default, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Priority {
    Low,
    #[default]
    Normal,
    High,
}

#[derive(Debug, Clone, Copy, Default, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum PrivacyClass {
    #[default]
    Standard,
    Sensitive,
    Confidential,
}

/// The canonical request. Every inbound protocol is translated INTO this;
/// no provider-specific fields live here.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AiRequest {
    pub id: String,
    /// `provider/model` (e.g. `mock/echo`) or a route name (e.g. `coding`).
    pub model: String,
    #[serde(default)]
    pub system: Option<String>,
    pub messages: Vec<Message>,
    #[serde(default)]
    pub tools: Vec<ToolSpec>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub server_tools: Vec<ServerToolSpec>,
    #[serde(default)]
    pub response_format: Option<ResponseFormat>,
    #[serde(default)]
    pub stream: bool,
    #[serde(default)]
    pub max_output_tokens: Option<u32>,
    #[serde(default)]
    pub temperature: Option<f32>,
    #[serde(default)]
    pub priority: Priority,
    #[serde(default)]
    pub privacy_class: PrivacyClass,
    /// Free-form passthrough metadata (never secrets).
    #[serde(default)]
    pub metadata: BTreeMap<String, String>,
    /// Gateway attribution (NOT sent upstream): the tenant this request is billed
    /// to + an optional project label, resolved from the API key at the edge.
    /// Drives per-tenant usage attribution and quota enforcement.
    #[serde(default)]
    pub tenant: Option<String>,
    #[serde(default)]
    pub project: Option<String>,
    /// OpenAI request params we don't model as typed fields — `top_p`, `stop`,
    /// `seed`, `frequency_penalty`, `presence_penalty`, `n`, `tool_choice`,
    /// `parallel_tool_calls`, `logit_bias`, `logprobs`, `stream_options`,
    /// `user`, … — captured verbatim and forwarded to OpenAI-shaped upstreams
    /// for full API compatibility. Non-OpenAI targets ignore it.
    #[serde(default, skip_serializing_if = "serde_json::Map::is_empty")]
    pub passthrough: serde_json::Map<String, Json>,
    /// Protocol-scoped wire parameters that are meaningful only when routing
    /// back to the same client protocol. This keeps Anthropic-only knobs from
    /// leaking into OpenAI-shaped upstreams.
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub protocol_passthrough: BTreeMap<String, serde_json::Map<String, Json>>,
    /// Cache breakpoint at the end of the system prompt (provider-agnostic).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub system_cache_hint: Option<CacheHint>,
    /// Cache breakpoint after the tool definitions (provider-agnostic).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tools_cache_hint: Option<CacheHint>,
}

impl AiRequest {
    /// Rough prompt-size estimate: a chars/4 heuristic over system +
    /// message text + tool schemas, plus a flat 1600 per image. Not
    /// provider-exact; used for `/v1/messages/count_tokens` and for
    /// wake-aware routing's "is this request small" check.
    pub fn estimated_input_tokens(&self) -> u64 {
        let mut chars = self.system.as_deref().map(str::len).unwrap_or(0);
        let mut image_tokens = 0;
        for message in &self.messages {
            for part in &message.content {
                match part {
                    ContentPart::Text { text } => chars += text.len(),
                    ContentPart::Reasoning { text, .. } => chars += text.len(),
                    ContentPart::Citation { url, .. } => chars += url.len(),
                    ContentPart::ServerToolResult { content, .. } => chars += content.len(),
                    ContentPart::ServerToolUse { name, .. } => chars += name.len(),
                    ContentPart::Image { .. } => image_tokens += 1_600,
                    ContentPart::ToolUse { name, args, .. } => {
                        chars += name.len() + args.to_string().len()
                    }
                    ContentPart::ToolResult { content, .. } => chars += content.len(),
                }
            }
        }
        for tool in &self.tools {
            chars += tool.name.len() + tool.parameters.to_string().len();
        }
        (chars as u64).div_ceil(4) + image_tokens
    }

    pub fn new(model: impl Into<String>, messages: Vec<Message>) -> Self {
        AiRequest {
            id: crate::new_id("req"),
            model: model.into(),
            system: None,
            messages,
            tools: Vec::new(),
            server_tools: Vec::new(),
            response_format: None,
            stream: false,
            max_output_tokens: None,
            temperature: None,
            priority: Priority::Normal,
            privacy_class: PrivacyClass::Standard,
            metadata: BTreeMap::new(),
            tenant: None,
            project: None,
            passthrough: serde_json::Map::new(),
            protocol_passthrough: BTreeMap::new(),
            system_cache_hint: None,
            tools_cache_hint: None,
        }
    }

    pub fn requires_tools(&self) -> bool {
        !self.tools.is_empty()
    }

    pub fn requires_server_tools(&self) -> bool {
        !self.server_tools.is_empty()
    }

    pub fn required_server_tool_protocols(&self) -> BTreeSet<ServerToolProtocol> {
        self.server_tools.iter().map(|tool| tool.protocol).collect()
    }

    pub fn requires_vision(&self) -> bool {
        self.image_count() > 0
    }

    pub fn image_count(&self) -> usize {
        self.messages
            .iter()
            .flat_map(|message| &message.content)
            .filter(|part| matches!(part, ContentPart::Image { .. }))
            .count()
    }

    /// Remove every image part, replacing each with a short text marker, and
    /// return how many were dropped. Used ONLY when the router has already
    /// recorded a `vision_in` capability fallback: no configured target on the
    /// route can accept images, so the choice is a degraded text answer or a
    /// dead request.
    ///
    /// The marker is not decoration — a model handed a question about "this
    /// screenshot" with the screenshot silently missing will confabulate an
    /// answer about an image it never saw. Telling it the image was dropped is
    /// what makes the degraded path honest rather than merely quiet.
    pub fn strip_image_parts(&mut self, marker: &str) -> usize {
        let mut dropped = 0;
        for message in &mut self.messages {
            for part in message.content.iter_mut() {
                if matches!(part, ContentPart::Image { .. }) {
                    *part = ContentPart::text(marker);
                    dropped += 1;
                }
            }
        }
        dropped
    }

    pub fn required_image_sources(&self) -> BTreeSet<ImageSourceKind> {
        self.messages
            .iter()
            .flat_map(|message| &message.content)
            .filter_map(ContentPart::image_source_kind)
            .collect()
    }

    pub fn validate_canonical(&self) -> Result<(), String> {
        for message in &self.messages {
            for part in &message.content {
                part.validate()?;
            }
        }
        Ok(())
    }

    /// Last user message's plain text, if any.
    pub fn last_user_text(&self) -> Option<String> {
        self.messages
            .iter()
            .rev()
            .find(|m| m.role == Role::User)
            .map(|m| m.text())
    }
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum FinishReason {
    Stop,
    Length,
    ToolCalls,
    ContentFilter,
    Error,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct EnergyUsage {
    /// Provider-reported energy consumed by this request, when measured.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub energy_joules: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub energy_kwh: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub duration_seconds: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub measurement_available: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub attribution_method: Option<String>,
    /// Provider usage-summary fields. These are carried as metadata only;
    /// Switchback's own billing ledger remains `cost_micros`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub energy_kwh_consumed: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub energy_kwh_charged: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub accounting_method: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub total_cost_usd: Option<f64>,
}

impl EnergyUsage {
    pub fn has_measured_energy(&self) -> bool {
        self.measurement_available != Some(false)
            && (self.energy_joules.is_some()
                || self.energy_kwh.is_some()
                || self.energy_kwh_consumed.is_some()
                || self.energy_kwh_charged.is_some())
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct Usage {
    #[serde(default)]
    pub input_tokens: u64,
    #[serde(default)]
    pub output_tokens: u64,
    #[serde(default)]
    pub cached_input_tokens: u64,
    #[serde(default)]
    pub reasoning_tokens: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub energy: Option<EnergyUsage>,
    /// The engine's own timing of this request, when it reports one (for
    /// example a llama.cpp server's `timings`). Metadata only: it feeds the
    /// per-request speed numbers and is never sent back to a client.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub engine_timings: Option<EngineTimings>,
}

/// Provider-agnostic engine timing of one request: how many prompt tokens
/// the engine processed and how long that took, and how many tokens it
/// generated and how long that took. Each field is optional; a speed is
/// derived only from a matching count and time.
#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct EngineTimings {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub prompt_tokens: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub prompt_ms: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub decode_tokens: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub decode_ms: Option<f64>,
    /// Prompt tokens the engine reused from its prefix cache (llama.cpp
    /// `timings.cache_n`, or `tokens_cached`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cache_tokens: Option<u64>,
    /// Draft tokens speculative decoding proposed (`draft_n`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub draft_tokens: Option<u64>,
    /// Draft tokens the model accepted (`draft_n_accepted`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub draft_accepted: Option<u64>,
    /// The engine slot that served the request (llama.cpp `id_slot`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub slot: Option<u32>,
}

impl EngineTimings {
    /// Prompt tokens per second, when both the count and a positive time
    /// are known.
    pub fn prompt_tokens_per_sec(&self) -> Option<f64> {
        rate(self.prompt_tokens?, self.prompt_ms?)
    }

    /// Generated tokens per second, when both the count and a positive time
    /// are known.
    pub fn decode_tokens_per_sec(&self) -> Option<f64> {
        rate(self.decode_tokens?, self.decode_ms?)
    }
}

fn rate(tokens: u64, ms: f64) -> Option<f64> {
    (tokens > 0 && ms.is_finite() && ms > 0.0).then_some(tokens as f64 / (ms / 1000.0))
}

impl Usage {
    /// Take a newer usage report in place of this one (each report
    /// supersedes the last), keeping engine timings seen earlier when the
    /// newer report carries none.
    pub fn replace_with(&mut self, latest: Usage) {
        let timings = self.engine_timings.take();
        *self = latest;
        if self.engine_timings.is_none() {
            self.engine_timings = timings;
        }
    }

    pub fn total(&self) -> u64 {
        self.input_tokens + self.output_tokens
    }

    /// Every prompt token, cached or not. `input_tokens` excludes the
    /// cached ones (the Anthropic convention the cost code assumes), so a
    /// wire format whose prompt count includes them (OpenAI, Responses,
    /// Gemini) renders this sum.
    pub fn prompt_tokens(&self) -> u64 {
        self.input_tokens.saturating_add(self.cached_input_tokens)
    }

    /// Fill `cached_input_tokens` from the engine's own count of prompt
    /// tokens reused from its prefix cache (llama.cpp `cache_n` /
    /// `tokens_cached`) when the usage report did not say. The tokens it
    /// adds move out of `input_tokens`, so the prompt total stays the same
    /// and no token is charged twice.
    pub fn fill_cached_from_timings(&mut self) {
        if let Some(cached) = self.engine_timings.as_ref().and_then(|t| t.cache_tokens) {
            let added = cached
                .saturating_sub(self.cached_input_tokens)
                .min(self.input_tokens);
            self.cached_input_tokens += added;
            self.input_tokens -= added;
        }
    }
}

/// A fully-assembled (non-streamed, or collected-from-stream) response.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AiResponse {
    pub id: String,
    pub model: String,
    pub message: Message,
    pub finish_reason: FinishReason,
    pub usage: Usage,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolCallStart {
    pub index: u32,
    pub id: String,
    pub name: String,
}

/// The normalized streaming event. EVERY adapter emits this stream; the
/// non-streaming response is produced by collecting it. One path.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
pub enum AiStreamEvent {
    MessageStart {
        id: String,
        model: String,
    },
    TextDelta {
        text: String,
    },
    ReasoningDelta {
        text: String,
    },
    ToolCallStart(ToolCallStart),
    ToolCallArgsDelta {
        index: u32,
        json: String,
    },
    ToolCallEnd {
        index: u32,
    },
    /// A model-generated image, emitted complete (base64). Coding backends never
    /// emit this; carried so an image-capable upstream stays faithful.
    OutputImage {
        media_type: String,
        data: String,
    },
    /// A source citation/annotation on the output (web search / RAG).
    Citation {
        url: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        title: Option<String>,
    },
    /// Lifecycle of a provider-run server tool (web_search / code_interpreter /
    /// file_search): `status` is in_progress / searching / completed / etc.
    ServerToolCall {
        id: String,
        name: String,
        status: String,
    },
    UsageDelta {
        usage: Usage,
    },
    /// The engine's own timing of this request (for example the `timings`
    /// a llama.cpp server adds to its last chunk). Metadata for the gateway's
    /// speed numbers: the meter folds it into the request's [`Usage`], and no
    /// egress encoder ever sends it to a client.
    EngineTimings {
        timings: EngineTimings,
    },
    MessageEnd {
        finish_reason: FinishReason,
    },
    Error {
        message: String,
        class: crate::ErrorClass,
    },
}

#[cfg(test)]
mod tests {
    use super::*;

    // llama.cpp's `prompt_tokens` includes the cache it reused; the
    // tokens taken from `cache_n` move out of `input_tokens` so the prompt
    // total stays the same and none is charged twice.
    #[test]
    fn cached_tokens_from_timings_move_out_of_input() {
        let timings = |cache| EngineTimings {
            cache_tokens: Some(cache),
            ..EngineTimings::default()
        };
        let mut usage = Usage {
            input_tokens: 1000,
            engine_timings: Some(timings(800)),
            ..Usage::default()
        };
        usage.fill_cached_from_timings();
        assert_eq!((usage.input_tokens, usage.cached_input_tokens), (200, 800));
        assert_eq!(usage.prompt_tokens(), 1000);
        // Already split by the usage report: nothing moves.
        usage.fill_cached_from_timings();
        assert_eq!((usage.input_tokens, usage.cached_input_tokens), (200, 800));
        // A cache count larger than the prompt never underflows.
        let mut usage = Usage {
            input_tokens: 10,
            engine_timings: Some(timings(64)),
            ..Usage::default()
        };
        usage.fill_cached_from_timings();
        assert_eq!((usage.input_tokens, usage.cached_input_tokens), (0, 10));
    }

    #[test]
    fn message_text_concats_text_parts_only() {
        let m = Message {
            role: Role::Assistant,
            content: vec![
                ContentPart::text("hello "),
                ContentPart::ToolUse {
                    id: "1".into(),
                    name: "x".into(),
                    args: Json::Null,
                },
                ContentPart::text("world"),
            ],
            cache_hint: None,
        };
        assert_eq!(m.text(), "hello world");
    }

    #[test]
    fn request_round_trips_json() {
        let req = AiRequest::new("mock/echo", vec![Message::user("hi")]);
        let s = serde_json::to_string(&req).unwrap();
        let back: AiRequest = serde_json::from_str(&s).unwrap();
        assert_eq!(back.model, "mock/echo");
        assert_eq!(back.last_user_text().as_deref(), Some("hi"));
    }

    #[test]
    fn image_sources_round_trip_and_report_requirements() {
        let req = AiRequest::new(
            "vision",
            vec![Message {
                role: Role::User,
                content: vec![
                    ContentPart::image_base64("image/png", "abc"),
                    ContentPart::image_url(
                        "https://example.test/image.png",
                        Some(ImageDetail::Low),
                    ),
                    ContentPart::image_file_ref(
                        Some("openai"),
                        "file_123",
                        Some(ImageDetail::Auto),
                    ),
                ],
                cache_hint: None,
            }],
        );

        let json = serde_json::to_string(&req).unwrap();
        let back: AiRequest = serde_json::from_str(&json).unwrap();

        assert!(back.requires_vision());
        assert_eq!(back.image_count(), 3);
        assert_eq!(
            back.required_image_sources(),
            BTreeSet::from([
                ImageSourceKind::InlineBase64,
                ImageSourceKind::RemoteUrl,
                ImageSourceKind::ProviderFileRef,
            ])
        );
        assert!(back.validate_canonical().is_ok());
    }

    #[test]
    fn image_validation_rejects_bad_inline_images() {
        let request = AiRequest::new(
            "vision",
            vec![Message {
                role: Role::User,
                content: vec![ContentPart::Image {
                    source: ImageSource::InlineBase64 {
                        media_type: "text/plain".to_string(),
                        data: "abc".to_string(),
                    },
                    detail: None,
                }],
                cache_hint: None,
            }],
        );

        let err = request.validate_canonical().unwrap_err();
        assert!(err.contains("not image/*"));
    }
}
