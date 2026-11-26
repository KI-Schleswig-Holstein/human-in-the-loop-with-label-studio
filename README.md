# Label Studio feedback loop

This project demonstrates a human-in-the-loop workflow: people annotate data,
and an LLM directly incorporates their feedback into revised records.

A local demonstration of human review with Label Studio and an
OpenAI-compatible chat-completions API:

1. Start Label Studio and import the example records.
2. Leave a review comment on a record.
3. Run `sync` to send the record and submitted feedback to your configured LLM
   endpoint and create a revised record.
4. Review the revision and repeat.

The examples in `data/records.json` are animal profiles with features such as
size, weight, lifespan, habitat, and diet. Replace them with your own records as
needed. Do not use real or sensitive information unless your LLM provider and
deployment are approved for it.

## Requirements

- Python 3.10 or later
- Docker with the Compose plugin
- A Label Studio API token
- An API token for your OpenAI-compatible endpoint to apply feedback

## Quick start

From this directory:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
cp .env.example .env
```

Start Label Studio:

```bash
label-studio-feedback-loop start
```

Open [http://localhost:8081](http://localhost:8081), create the initial user
account, and create a personal access token in account settings. Add this token
and your LLM API token to `.env`:

```dotenv
LABEL_STUDIO_API_KEY=your-label-studio-token
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_API_KEY=your-llm-token
OPENAI_MODEL=gpt-4o-mini
```

For another provider, set `OPENAI_BASE_URL` to its OpenAI-compatible API base URL
(or full `/chat/completions` URL), `OPENAI_API_KEY` to its token, and
`OPENAI_MODEL` to a model available there.

Create the demo project and import the example records:

```bash
label-studio-feedback-loop seed
```

In Label Studio, submit a comment on a record task, then apply new feedback and
create the next revision:

```bash
label-studio-feedback-loop sync
```

Comments must be submitted as annotations in Label Studio. Use the comment box
for general feedback, or select text and add an inline comment to attach feedback
to a specific passage. Both are applied by `sync`. Saved drafts are not applied;
`sync` reports when review-comment drafts need to be submitted. The configured
LLM revises each affected record using its current content and new submitted
feedback. The new task also includes a **Previously submitted
feedback** section. After reviewing it, leave another comment and run `sync`
again. Older Label Studio tasks for a record are deleted after the replacement
revision has been created successfully.

The local record, revision, and processed-feedback state is stored in
`data/state.json`; it is ignored by Git.

Stop the container when finished:

```bash
label-studio-feedback-loop stop
```

Label Studio's project data persists in a Docker volume between starts.

## Configuration

| Variable | Default | Description |
| --- | --- | --- |
| `LABEL_STUDIO_URL` | `http://localhost:8081` | Local Label Studio URL |
| `LABEL_STUDIO_API_KEY` | *(required for `seed` and `sync`)* | API token from Label Studio |
| `LABEL_STUDIO_PROJECT_NAME` | `Feedback Loop Demo` | Project to create or reuse |
| `LABEL_STUDIO_AUTH_SCHEME` | `Token` | `Bearer` for personal access tokens; `Token` for legacy API tokens |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible API base URL or `/chat/completions` endpoint |
| `OPENAI_API_KEY` | *(required when new feedback is synced)* | API token for the configured LLM endpoint |
| `OPENAI_MODEL` | `gpt-4o-mini` | Model name accepted by the configured endpoint |

`data/records.json` contains the example records, and `label_config.xml` defines
the review form. Each record must have a unique `record_id`, a `title`, and
textual `content`. The CLI reports API, Docker, and configuration errors rather
than silently skipping failed operations.
