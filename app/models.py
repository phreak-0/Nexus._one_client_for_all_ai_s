from dataclasses import dataclass, field
from typing import Dict, List, Literal, Optional, Tuple

ProviderId = Literal["gemini", "ai_studio", "deepseek", "claude", "chatgpt", "grok", "local"]
WorkspaceCategory = Literal["chat", "ai_studio", "local_ai", "plugins", "web"]


@dataclass(frozen=True)
class FontOption:
    id: str
    label: str
    qss_family: str
    description: str


FONT_OPTIONS: List[FontOption] = [
    FontOption("plus_jakarta", "Plus Jakarta Sans", "'Plus Jakarta Sans', 'Inter', 'Segoe UI', sans-serif", "Modern geometric sans"),
    FontOption("dm_sans", "DM Sans", "'DM Sans', 'Inter', 'Segoe UI', sans-serif", "Crisp low-contrast editorial"),
    FontOption("outfit", "Outfit", "'Outfit', 'Inter', 'Segoe UI', sans-serif", "Rounded futuristic display"),
    FontOption("manrope", "Manrope", "'Manrope', 'Inter', 'Segoe UI', sans-serif", "Clean technical precision"),
    FontOption("urbanist", "Urbanist", "'Urbanist', 'Inter', 'Segoe UI', sans-serif", "Sleek neo-grotesque"),
    FontOption("source_serif", "Source Serif 4", "'Source Serif 4', Georgia, serif", "Classic long-form reading"),
    FontOption("jetbrains_mono", "JetBrains Mono", "'JetBrains Mono', monospace", "Developer monospace"),
    FontOption("system", "System Sans", "'SF Pro Text', -apple-system, 'Segoe UI', sans-serif", "Native OS typography"),
]


@dataclass(frozen=True)
class ModelSpec:
    id: str
    provider: ProviderId
    display_name: str
    context_window: int
    default_token_budget: int
    strengths: List[str]
    supports_skills: bool = False
    supports_android_studio: bool = False
    cost_tier: Literal["low", "medium", "high"] = "medium"
    local_endpoint: str = ""
    local_backend: str = ""


@dataclass(frozen=True)
class LocalModelCatalogItem:
    tag: str
    name: str
    family: str
    size_label: str
    min_ram_gb: int
    summary: str
    strengths: List[str]


@dataclass(frozen=True)
class ClaudeSkill:
    id: str
    name: str
    category: str
    description: str
    system_directive: str
    is_plugin: bool = False
    supported_providers: Tuple[str, ...] = ("claude",)
    source_tag: str = ""


@dataclass
class ChatMessage:
    role: Literal["user", "assistant", "system"]
    content: str
    model_id: Optional[str] = None
    provider: Optional[ProviderId] = None
    tokens_used: int = 0
    handoff_note: Optional[str] = None
    route_reason: Optional[str] = None
    image_b64: Optional[str] = None
    image_prompt: Optional[str] = None
    timestamp: Optional[float] = None
    duration_ms: Optional[int] = None
    process_steps: Optional[List[Dict[str, object]]] = field(default=None)


SUPPORTED_MODELS: List[ModelSpec] = [
    ModelSpec(
        id="gemini-4-hydrogen",
        provider="gemini",
        display_name="Gemini 4 Hydrogen",
        context_window=1_000_000,
        default_token_budget=120_000,
        strengths=["general", "multimodal", "coding", "fast"],
        cost_tier="low",
    ),
    ModelSpec(
        id="gemini-3.1-flash-lite",
        provider="gemini",
        display_name="Gemini 3.1 Flash Lite",
        context_window=1_000_000,
        default_token_budget=200_000,
        strengths=["basic", "summarization", "fast"],
        cost_tier="low",
    ),
    ModelSpec(
        id="gemini-4-hydrogen-studio",
        provider="ai_studio",
        display_name="Google AI Studio · Android Builder",
        context_window=1_000_000,
        default_token_budget=120_000,
        strengths=["android", "compose", "ui_emulation", "coding"],
        supports_android_studio=True,
        cost_tier="low",
    ),
    ModelSpec(
        id="claude-sonnet-4-5",
        provider="claude",
        display_name="Claude Sonnet 4.5",
        context_window=200_000,
        default_token_budget=60_000,
        strengths=["coding", "writing", "analysis", "skills"],
        supports_skills=True,
        cost_tier="high",
    ),
    ModelSpec(
        id="claude-haiku-4-5",
        provider="claude",
        display_name="Claude Haiku 4.5",
        context_window=200_000,
        default_token_budget=100_000,
        strengths=["basic", "fast", "skills"],
        supports_skills=True,
        cost_tier="low",
    ),
    ModelSpec(
        id="gpt-4o",
        provider="chatgpt",
        display_name="ChatGPT · GPT-4o",
        context_window=128_000,
        default_token_budget=70_000,
        strengths=["general", "multimodal", "creative"],
        cost_tier="medium",
    ),
    ModelSpec(
        id="o3-mini",
        provider="chatgpt",
        display_name="ChatGPT · o3-mini",
        context_window=200_000,
        default_token_budget=50_000,
        strengths=["reasoning", "math", "stem"],
        cost_tier="medium",
    ),
]


LOCAL_AI_CATALOG: List[LocalModelCatalogItem] = [
    LocalModelCatalogItem(
        tag="llama3.2:3b",
        name="Llama 3.2 (3B)",
        family="Meta",
        size_label="2.0 GB",
        min_ram_gb=8,
        summary="Fast, lightweight everyday assistant that runs smoothly on CPU or laptop GPUs.",
        strengths=["basic", "general", "fast"],
    ),
    LocalModelCatalogItem(
        tag="qwen2.5-coder:7b",
        name="Qwen 2.5 Coder (7B)",
        family="Alibaba Qwen",
        size_label="4.7 GB",
        min_ram_gb=12,
        summary="Strong local coding, refactoring, and debugging assistant across Python & TypeScript.",
        strengths=["coding", "debugging", "general"],
    ),
    LocalModelCatalogItem(
        tag="deepseek-r1:7b",
        name="DeepSeek R1 Distill (7B)",
        family="DeepSeek",
        size_label="4.7 GB",
        min_ram_gb=12,
        summary="Offline step-by-step reasoning and math solver with zero cloud usage.",
        strengths=["reasoning", "math", "stem"],
    ),
    LocalModelCatalogItem(
        tag="gemma3:4b",
        name="Gemma 3 (4B)",
        family="Google",
        size_label="3.3 GB",
        min_ram_gb=8,
        summary="Compact open-weight Google model tuned for crisp summarization and Q&A.",
        strengths=["general", "basic", "summarization"],
    ),
    LocalModelCatalogItem(
        tag="phi4-mini:3.8b",
        name="Phi-4 Mini (3.8B)",
        family="Microsoft",
        size_label="2.5 GB",
        min_ram_gb=8,
        summary="High-density logic and instruction follower ideal for resource-constrained PCs.",
        strengths=["reasoning", "basic", "fast"],
    ),
    LocalModelCatalogItem(
        tag="mistral:7b",
        name="Mistral (7B)",
        family="Mistral AI",
        size_label="4.1 GB",
        min_ram_gb=12,
        summary="Balanced general-purpose writing and analysis model with 32K context.",
        strengths=["general", "writing"],
    ),
]


CLAUDE_OFFICIAL_SKILLS: List[ClaudeSkill] = [
    ClaudeSkill(
        id="rea_github",
        name="REA · Reverse Engineer Everything",
        category="Reverse Engineering",
        is_plugin=True,
        supported_providers=("claude",),
        source_tag="github.com/reverse-engineer-everything",
        description="GitHub REA binary, protocol, APK, firmware & API reverse-engineering toolkit. ",
        system_directive="Plugin active [REA · Reverse Engineer Everything (GitHub)]: Apply structured static/dynamic binary, protocol, AST, APK/ELF/PE, and network-trace reverse-engineering workflows cleanly.",
    ),
    ClaudeSkill(
        id="mcp_github",
        name="GitHub Plugin (MCP)",
        category="Plugin",
        is_plugin=True,
        supported_providers=("claude",),
        source_tag="@modelcontextprotocol/server-github",
        description="Read repositories, PR diffs, issues, and commit history via Claude Desktop GitHub MCP.",
        system_directive="Claude Plugin active [GitHub MCP]: Structure repository, PR, and issue workflows cleanly with exact file paths and patch diffs.",
    ),
    ClaudeSkill(
        id="mcp_filesystem",
        name="Filesystem Plugin (MCP)",
        category="Plugin",
        is_plugin=True,
        supported_providers=("claude",),
        source_tag="@modelcontextprotocol/server-filesystem",
        description="Inspect local directory trees, search symbols, and apply multi-file refactors safely.",
        system_directive="Claude Plugin active [Filesystem MCP]: Organize multi-file edits cleanly with explicit file paths and verification commands.",
    ),
    ClaudeSkill(
        id="mcp_gdrive",
        name="Google Drive & Docs Plugin",
        category="Plugin",
        is_plugin=True,
        supported_providers=("claude",),
        source_tag="@modelcontextprotocol/server-gdrive",
        description="Reference Workspace specs, spreadsheets, and technical design docs inside Claude Desktop.",
        system_directive="Claude Plugin active [Google Drive MCP]: Synthesize specifications, tables, and project docs cleanly with structured citations.",
    ),
    ClaudeSkill(
        id="mcp_postgres",
        name="Postgres & SQL Plugin (MCP)",
        category="Plugin",
        is_plugin=True,
        supported_providers=("claude",),
        source_tag="@modelcontextprotocol/server-postgres",
        description="Inspect relational schemas, write parameterized SQL, and optimize query plans.",
        system_directive="Claude Plugin active [Postgres MCP]: Provide safe parameterized SQL queries, schema migrations, and index recommendations.",
    ),
    ClaudeSkill(
        id="mcp_figma",
        name="Figma Design Plugin (MCP)",
        category="Plugin",
        is_plugin=True,
        supported_providers=("claude",),
        source_tag="figma-mcp",
        description="Translate design tokens, frames, and component specs directly into clean UI code.",
        system_directive="Claude Plugin active [Figma MCP]: Map spacing, typography, and component states accurately into production UI code.",
    ),
    ClaudeSkill(
        id="mcp_slack",
        name="Slack Workspace Plugin (MCP)",
        category="Plugin",
        is_plugin=True,
        supported_providers=("claude",),
        source_tag="@modelcontextprotocol/server-slack",
        description="Summarize threads, draft channel updates, and coordinate engineering incidents.",
        system_directive="Claude Plugin active [Slack MCP]: Format concise channel updates, incident summaries, and thread action items.",
    ),
    ClaudeSkill(
        id="mcp_memory",
        name="Knowledge Graph Memory (MCP)",
        category="Plugin",
        is_plugin=True,
        supported_providers=("claude",),
        source_tag="@modelcontextprotocol/server-memory",
        description="Persist structured entities, architecture decisions, and project relations across chats.",
        system_directive="Claude Plugin active [Memory Graph MCP]: Preserve and recall structured entity relationships and prior design decisions.",
    ),
    ClaudeSkill(
        id="mcp_puppeteer",
        name="Puppeteer Browser Plugin (MCP)",
        category="Plugin",
        is_plugin=True,
        supported_providers=("claude",),
        source_tag="@modelcontextprotocol/server-puppeteer",
        description="Drive headless browser automation, DOM inspections, and visual checks.",
        system_directive="Claude Plugin active [Puppeteer MCP]: Write resilient DOM selectors, browser scripts, and screenshot verification steps.",
    ),
    ClaudeSkill(
        id="mcp_sequential_thinking",
        name="Sequential Thinking (MCP)",
        category="Plugin",
        is_plugin=True,
        supported_providers=("claude",),
        source_tag="@modelcontextprotocol/server-sequential-thinking",
        description="Break hard multi-step architecture and debugging problems into verifiable thoughts.",
        system_directive="Claude Plugin active [Sequential Thinking MCP]: Decompose complex problems into explicit, verifiable intermediate hypotheses.",
    ),
    ClaudeSkill(
        id="artifacts",
        name="Artifacts",
        category="Workspace",
        supported_providers=("claude",),
        description="Render structured standalone code, UI previews, SVG, and documents.",
        system_directive="Skill active [Artifacts]: Output complete self-contained code/document blocks clearly tagged for side-by-side preview.",
    ),
    ClaudeSkill(
        id="extended_thinking",
        name="Extended Thinking",
        category="Reasoning",
        supported_providers=("claude",),
        description="Allocate deeper step-by-step verification before answering.",
        system_directive="Skill active [Extended Thinking]: Reason systematically through edge cases and tradeoffs before presenting the final answer.",
    ),
    ClaudeSkill(
        id="web_search",
        name="Web Search",
        category="Knowledge",
        supported_providers=("claude",),
        description="Prefer verified up-to-date references and structured citations.",
        system_directive="Skill active [Web Search]: Include citations, verification dates, and note any knowledge cutoff constraints.",
    ),
    ClaudeSkill(
        id="analysis_tool",
        name="Analysis Tool",
        category="Execution",
        supported_providers=("claude",),
        description="Structured JavaScript/Python data & math computation workflow.",
        system_directive="Skill active [Analysis Tool]: Show exact quantitative calculations and reproducible scripts for numerical tasks.",
    ),
    ClaudeSkill(
        id="projects",
        name="Projects Context",
        category="Memory",
        supported_providers=("claude",),
        description="Pin architectural rules and shared project conventions.",
        system_directive="Skill active [Projects Context]: Maintain strict consistency with prior architectural choices in this thread.",
    ),
]


PROVIDER_PORTALS: Dict[ProviderId, Dict[str, str]] = {
    "gemini": {
        "name": "Google Gemini",
        "login_url": "https://aistudio.google.com/apikey",
        "keys_url": "https://aistudio.google.com/apikey",
    },
    "ai_studio": {
        "name": "Google AI Studio",
        "login_url": "https://aistudio.google.com/",
        "keys_url": "https://aistudio.google.com/apikey",
    },
    "claude": {
        "name": "Anthropic Claude",
        "login_url": "https://console.anthropic.com/settings/keys",
        "keys_url": "https://console.anthropic.com/settings/keys",
    },
    "chatgpt": {
        "name": "OpenAI ChatGPT",
        "login_url": "https://platform.openai.com/api-keys",
        "keys_url": "https://platform.openai.com/api-keys",
    },
    "local": {
        "name": "Local AI (Ollama / LM Studio)",
        "login_url": "https://ollama.com/library",
        "keys_url": "https://ollama.com/download",
    },
}

CLAUDE_OFFICIAL_SKILLS += [
    ClaudeSkill(
        id="anthropic_docx",
        name='Word Documents (docx)',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/docx",
        description='Create, edit and analyze .docx files with tracked changes, comments and formatting.',
        system_directive="Official Claude Skill active [Word Documents (docx)]: follow the docx skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_pdf",
        name='PDF Toolkit',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/pdf",
        description='Extract text and tables, merge, split, fill forms and create PDFs.',
        system_directive="Official Claude Skill active [PDF Toolkit]: follow the pdf skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_pptx",
        name='PowerPoint (pptx)',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/pptx",
        description='Build and edit slide decks with layouts, speaker notes and comments.',
        system_directive="Official Claude Skill active [PowerPoint (pptx)]: follow the pptx skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_xlsx",
        name='Excel (xlsx)',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/xlsx",
        description='Create and edit spreadsheets with formulas, formatting, charts and data analysis.',
        system_directive="Official Claude Skill active [Excel (xlsx)]: follow the xlsx skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_frontend_design",
        name='Frontend Design',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/frontend-design",
        description='Distinctive, production-grade UI instead of generic templated looks.',
        system_directive="Official Claude Skill active [Frontend Design]: follow the frontend-design skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_algorithmic_art",
        name='Algorithmic Art',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/algorithmic-art",
        description='Generative art with p5.js, seeded randomness and interactive parameters.',
        system_directive="Official Claude Skill active [Algorithmic Art]: follow the algorithmic-art skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_canvas_design",
        name='Canvas Design',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/canvas-design",
        description='Original visual art and posters as PNG/PDF with strong design philosophy.',
        system_directive="Official Claude Skill active [Canvas Design]: follow the canvas-design skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_brand_guidelines",
        name='Brand Guidelines',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/brand-guidelines",
        description='Apply official brand colours and typography to artifacts.',
        system_directive="Official Claude Skill active [Brand Guidelines]: follow the brand-guidelines skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_theme_factory",
        name='Theme Factory',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/theme-factory",
        description='Style artifacts (slides, docs, pages) with ready-made or custom themes.',
        system_directive="Official Claude Skill active [Theme Factory]: follow the theme-factory skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_web_artifacts_builder",
        name='Web Artifacts Builder',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/web-artifacts-builder",
        description='Build multi-component HTML artifacts with React, Tailwind and shadcn/ui.',
        system_directive="Official Claude Skill active [Web Artifacts Builder]: follow the web-artifacts-builder skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_webapp_testing",
        name='Web App Testing',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/webapp-testing",
        description='Test local web apps with Playwright: UI checks, screenshots, logs.',
        system_directive="Official Claude Skill active [Web App Testing]: follow the webapp-testing skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_mcp_builder",
        name='MCP Server Builder',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/mcp-builder",
        description='Guide for building high-quality MCP servers in Python or TypeScript.',
        system_directive="Official Claude Skill active [MCP Server Builder]: follow the mcp-builder skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_skill_creator",
        name='Skill Creator',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/skill-creator",
        description='Create, improve and evaluate new skills.',
        system_directive="Official Claude Skill active [Skill Creator]: follow the skill-creator skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_doc_coauthoring",
        name='Doc Co-authoring',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/doc-coauthoring",
        description='Structured workflow for co-writing docs, specs and proposals.',
        system_directive="Official Claude Skill active [Doc Co-authoring]: follow the doc-coauthoring skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_internal_comms",
        name='Internal Comms',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/internal-comms",
        description='Status reports, newsletters, FAQs and company updates in house formats.',
        system_directive="Official Claude Skill active [Internal Comms]: follow the internal-comms skill conventions from github.com/anthropics/skills when relevant.",
    ),
    ClaudeSkill(
        id="anthropic_slack_gif_creator",
        name='Slack GIF Creator',
        category="Official Skill",
        is_plugin=False,
        supported_providers=("claude",),
        source_tag="github.com/anthropics/skills/slack-gif-creator",
        description='Animated GIFs optimised for Slack size limits.',
        system_directive="Official Claude Skill active [Slack GIF Creator]: follow the slack-gif-creator skill conventions from github.com/anthropics/skills when relevant.",
    ),
]
