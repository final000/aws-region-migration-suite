# AWS Region Migration Assessment Suite

> ⚠️ **Pilot Phase** — This tool is under active development and not yet production-ready. APIs, output formats, and behavior may change without notice. Use at your own discretion and always verify results independently.

Evaluate the feasibility and service readiness of migrating AWS workloads between regions. The v1 suite ships 5 MCP tools across 3 engines: Parity Analyzer, Impact Assessor, and Report Generator.

---

## For Users: Install as a Kiro Power

If you just want to use the tools, install the Kiro Power:

1. Open the Powers panel in Kiro
2. Click "Add Custom Power"
3. Select "Git Repository"
4. Enter: `https://github.com/final000/aws-region-migration-suite`
5. Set the subdirectory to: `powers/aws-region-migration`

That's it. The MCP server installs automatically via `uvx`. You'll need:
- `uv` installed ([install guide](https://docs.astral.sh/uv/getting-started/installation/))
- AWS credentials with read-only access (`~/.aws/credentials` or environment variables). The tools never create, modify, or delete any resources — they only read service availability and resource inventory data.

Full usage docs are in [`powers/aws-region-migration/POWER.md`](powers/aws-region-migration/POWER.md).

---

## For Contributors: Development Setup

### Prerequisites

- Python 3.10+
- AWS credentials with read access (for integration tests)

### Getting Started

```bash
git clone https://github.com/final000/aws-region-migration-suite.git
cd aws-region-migration-suite
pip install -e ".[dev]"
```

### Running the MCP Server Locally

```bash
# stdio transport (for Kiro, Claude Code)
python -m src

# HTTP transport (for remote clients)
python -m src --transport http --host 0.0.0.0 --port 8000
```

### MCP Configuration (Local Dev)

Add to `.kiro/settings/mcp.json`:

```json
{
  "mcpServers": {
    "aws-region-migration": {
      "command": "python3",
      "args": ["-m", "src"],
      "cwd": "/path/to/aws-region-migration-suite"
    }
  }
}
```

### Running Tests

```bash
# Full suite with timeout
pytest --timeout=120

# Fail-fast during development
pytest -x --timeout=120

# Specific test file
pytest tests/test_analyzer.py -v

# Only unit tests (no real AWS calls)
pytest --ignore=tests/test_parity_integration_apse1_vs_apse7.py --timeout=120
```

### Project Structure

```
src/
├── mcp_server/server.py          # MCP tool registration (FastMCP)
├── tools/
│   ├── parity_analyzer/          # 5-layer service parity detection
│   │   ├── analyzer.py           # Orchestrator
│   │   ├── layer0_knowledge.py   # AWS Knowledge MCP Server
│   │   ├── layer1_ssm.py         # SSM Parameter Store
│   │   ├── layer2_botocore.py    # botocore endpoints.json
│   │   ├── layer3_features.py    # Service-specific API probes
│   │   ├── layer4_sku.py         # Pricing/instance type detection
│   │   ├── feature_overrides.yaml # Curated feature data
│   │   └── cross_validation.py   # Layer 0 vs live API merge
│   ├── impact_assessor/          # Resource inventory + classification
│   │   ├── assessor.py           # Main entry point
│   │   ├── discovery.py          # 3-tier discovery selection
│   │   ├── resource_explorer_discovery.py
│   │   ├── classifier.py         # Resource-to-gap mapping
│   │   └── readiness.py          # Migration readiness score
│   └── report_generator/         # Consolidated report
├── models/                       # Pydantic data models
├── ai/                           # AI enrichment + validation
└── utils/                        # Input validation, IAM checks
tests/                            # pytest + hypothesis
powers/aws-region-migration/      # Kiro Power (distributable)
```

### Key Design Docs

- [`aws-region-migration-tool-design.md`](aws-region-migration-tool-design.md) — Full architecture and design
- [`.kiro/specs/aws-region-migration-tool/`](.kiro/specs/aws-region-migration-tool/) — Requirements, design spec, and task list
- [`.kiro/steering/`](.kiro/steering/) — Development steering rules

### Architecture

All data processing is deterministic — AI is only used for report narratives, never for availability checks or math. The parity analyzer runs 5 detection layers concurrently:

| Layer | Source | What It Detects |
|-------|--------|----------------|
| 0 | AWS Knowledge MCP Server | Service + feature availability |
| 1 | SSM Parameter Store | Service exists in region |
| 2 | botocore endpoints.json | Sub-service API endpoints |
| 3 | Service APIs + curated YAML | Feature-level availability |
| 4 | EC2/RDS describe APIs | Instance types / SKUs |

### Coding Conventions

- Python 3.10+, `async/await`, `asyncio.gather` for concurrency
- Pydantic v2 models, type hints everywhere
- `logging.getLogger(__name__)` — no print statements
- Tests use `pytest`, `moto`, and `hypothesis`

See [`.kiro/steering/migration-tool-builder-agent.md`](.kiro/steering/migration-tool-builder-agent.md) for the full coding and testing conventions.
