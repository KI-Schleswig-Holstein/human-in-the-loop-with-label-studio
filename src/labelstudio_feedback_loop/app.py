from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence, TypedDict

from dotenv import load_dotenv
from labelstudio_feedback_loop.label_studio import LabelStudioClient
from labelstudio_feedback_loop.llm import OpenAICompatibleClient, normalize_content

LOGGER = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parents[2]
RECORDS_PATH = PROJECT_ROOT / "data" / "records.json"
STATE_PATH = PROJECT_ROOT / "data" / "state.json"
LABEL_CONFIG_PATH = PROJECT_ROOT / "label_config.xml"
COMMENT_FIELD = "review_comment"
INLINE_COMMENT_FIELD = "inline_comment"
FEEDBACK_FIELDS = {COMMENT_FIELD, INLINE_COMMENT_FIELD}


class Record(TypedDict):
    record_id: str
    title: str
    content: str


class Feedback(TypedDict):
    annotation_id: str
    reviewer: str
    comment: str


class RecordState(TypedDict):
    revision: int
    feedback: list[Feedback]
    processed_feedback_keys: list[str]
    content: str
    revision_pending: bool


class Settings(TypedDict):
    base_url: str
    api_key: str
    project_name: str
    auth_scheme: str
    llm_base_url: str
    llm_api_key: str
    llm_model: str


def load_records(path: Path = RECORDS_PATH) -> list[Record]:
    raw_records = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw_records, list):
        raise ValueError(f"{path} must contain a JSON list of records.")

    records: list[Record] = []
    seen_ids: set[str] = set()
    for record in raw_records:
        if not isinstance(record, dict):
            raise ValueError(f"{path} contains a record entry that is not an object.")
        record_id = record.get("record_id")
        title = record.get("title")
        content = record.get("content")
        if (
            not isinstance(record_id, str)
            or not record_id.strip()
            or not isinstance(title, str)
            or not title.strip()
            or not isinstance(content, str)
        ):
            raise ValueError(
                f"{path} records must have a non-empty record_id, title, and text content."
            )
        if record_id in seen_ids:
            raise ValueError(f"{path} contains duplicate record_id {record_id!r}.")
        seen_ids.add(record_id)
        records.append(
            Record(
                record_id=record_id,
                title=title.strip(),
                content=normalize_content(content),
            )
        )
    return records


def load_state(
    records: list[Record], path: Path = STATE_PATH
) -> dict[str, RecordState]:
    if path.exists():
        raw_state = json.loads(path.read_text(encoding="utf-8"))
        if (
            not isinstance(raw_state, dict)
            or not isinstance(raw_state.get("records"), dict)
        ):
            raise ValueError(f"{path} must contain an object with a 'records' object.")
        state = raw_state["records"]
    else:
        state = {}

    for record in records:
        record_id = record["record_id"]
        current = state.setdefault(
            record_id,
            {
                "revision": 1,
                "feedback": [],
                "processed_feedback_keys": [],
                "content": record["content"],
                "revision_pending": False,
            },
        )
        if isinstance(current, dict):
            if "content" not in current:
                current["content"] = record["content"]
            else:
                normalized = normalize_content(current["content"])
                if normalized != current["content"]:
                    current["content"] = normalized
                    current["revision_pending"] = True
            current.setdefault("revision_pending", False)
        if (
            not isinstance(current, dict)
            or not isinstance(current.get("revision"), int)
            or not isinstance(current.get("feedback"), list)
            or not isinstance(current.get("processed_feedback_keys"), list)
            or not isinstance(current.get("content"), str)
            or not isinstance(current.get("revision_pending"), bool)
        ):
            raise ValueError(f"Invalid workflow state for record {record_id}.")
    return state


def save_state(state: dict[str, RecordState], path: Path = STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(f"{path.suffix}.tmp")
    temporary_path.write_text(
        json.dumps({"records": state}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary_path.replace(path)


def extract_feedback(task: dict[str, Any]) -> list[Feedback]:
    feedback: list[Feedback] = []
    for annotation in task.get("annotations", []):
        if not isinstance(annotation, dict) or annotation.get("was_cancelled"):
            continue
        annotation_id = annotation.get("id")
        if annotation_id is None:
            continue
        reviewer = str(
            annotation.get("created_username")
            or annotation.get("completed_by")
            or "Label Studio user"
        )
        results = annotation.get("result", [])
        if not isinstance(results, list):
            continue
        inline_contexts = {
            str(result.get("id")): " ".join(
                str(part) for part in result["value"].get("text", [])
            )
            for result in results
            if isinstance(result, dict)
            and result.get("from_name") == "inline_comment_region"
            and isinstance(result.get("id"), str)
            and isinstance(result.get("value"), dict)
            and isinstance(result["value"].get("text"), list)
        }
        for result in results:
            if (
                not isinstance(result, dict)
                or result.get("from_name") not in FEEDBACK_FIELDS
            ):
                continue
            value = result.get("value", {})
            text = value.get("text", []) if isinstance(value, dict) else []
            if isinstance(text, str):
                comments = [text]
            elif isinstance(text, list):
                comments = [str(comment) for comment in text]
            else:
                comments = []
            for comment in comments:
                comment = comment.strip()
                if comment:
                    if result.get("from_name") == INLINE_COMMENT_FIELD:
                        selected_text = inline_contexts.get(str(result.get("id")), "")
                        if selected_text:
                            comment = f'Inline comment on "{selected_text}": {comment}'
                    feedback.append(
                        {
                            "annotation_id": str(annotation_id),
                            "reviewer": reviewer,
                            "comment": comment,
                        }
                    )
    return feedback


def count_review_comment_drafts(tasks: list[dict[str, Any]]) -> int:
    count = 0
    for task in tasks:
        for draft in task.get("drafts", []):
            if not isinstance(draft, dict):
                continue
            for result in draft.get("result", []):
                if (
                    not isinstance(result, dict)
                    or result.get("from_name") not in FEEDBACK_FIELDS
                    or not isinstance(result.get("value"), dict)
                ):
                    continue
                text = result["value"].get("text", [])
                if isinstance(text, str) and text.strip():
                    count += 1
                elif isinstance(text, list) and any(
                    str(comment).strip() for comment in text
                ):
                    count += 1
    return count


def incorporate_feedback(
    state: dict[str, RecordState], tasks: list[dict[str, Any]]
) -> set[str]:
    changed_record_ids: set[str] = set()
    for task in tasks:
        data = task.get("data", {})
        if not isinstance(data, dict):
            continue
        record_id = str(data.get("record_id", ""))
        record_state = state.get(record_id)
        if record_state is None:
            continue

        for item in extract_feedback(task):
            fingerprint = hashlib.sha256(
                f"{item['annotation_id']}\0{item['comment']}".encode("utf-8")
            ).hexdigest()
            if fingerprint in record_state["processed_feedback_keys"]:
                continue
            record_state["processed_feedback_keys"].append(fingerprint)
            record_state["feedback"].append(item)
            changed_record_ids.add(record_id)

    for record_id in changed_record_ids:
        state[record_id]["revision"] += 1
    return changed_record_ids


def task_data(record: Record, state: RecordState) -> dict[str, Any]:
    feedback_lines = [
        f"{item['reviewer']}: {item['comment']}" for item in state["feedback"]
    ]
    return {
        "record_id": record["record_id"],
        "revision": state["revision"],
        "title": record["title"],
        "content": state["content"],
        "review_feedback": "\n".join(feedback_lines) or "No prior feedback.",
    }


def ensure_current_tasks(
    client: LabelStudioClient,
    project_id: int,
    records: list[Record],
    state: dict[str, RecordState],
    existing_tasks: list[dict[str, Any]],
) -> int:
    existing_revisions = {
        (str(task.get("data", {}).get("record_id")), task.get("data", {}).get("revision"))
        for task in existing_tasks
        if isinstance(task.get("data"), dict)
    }
    created = 0
    for record in records:
        record_state = state[record["record_id"]]
        revision_key = (record["record_id"], record_state["revision"])
        if revision_key in existing_revisions:
            continue
        client.create_task(project_id, task_data(record, record_state))
        existing_revisions.add(revision_key)
        created += 1
    for record in records:
        record_id = record["record_id"]
        revision = state[record_id]["revision"]
        if (record_id, revision) not in existing_revisions:
            continue
        for task in existing_tasks:
            data = task.get("data")
            task_id = task.get("id")
            if (
                isinstance(data, dict)
                and str(data.get("record_id")) == record_id
                and data.get("revision") != revision
                and task_id is not None
            ):
                client.delete_task(int(task_id))
    return created


def load_settings() -> Settings:
    load_dotenv(PROJECT_ROOT / ".env")
    api_key = os.getenv("LABEL_STUDIO_API_KEY", "").strip()
    if not api_key:
        raise ValueError(
            "Set LABEL_STUDIO_API_KEY in this project's .env file before running seed or sync."
        )
    llm_base_url = os.getenv(
        "OPENAI_BASE_URL", "https://api.openai.com/v1"
    ).strip().rstrip("/")
    llm_model = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
    if not llm_base_url:
        raise ValueError("OPENAI_BASE_URL must not be empty.")
    if not llm_model:
        raise ValueError("OPENAI_MODEL must not be empty.")
    return Settings(
        base_url=os.getenv("LABEL_STUDIO_URL", "http://localhost:8081").rstrip("/"),
        api_key=api_key,
        project_name=os.getenv(
            "LABEL_STUDIO_PROJECT_NAME", "Feedback Loop Demo"
        ),
        auth_scheme=os.getenv("LABEL_STUDIO_AUTH_SCHEME", "Token"),
        llm_base_url=llm_base_url,
        llm_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        llm_model=llm_model,
    )


def apply_feedback(
    state: dict[str, RecordState],
    records: list[Record],
    tasks: list[dict[str, Any]],
    settings: Settings,
) -> set[str]:
    previous_counts = {
        record["record_id"]: len(state[record["record_id"]]["feedback"])
        for record in records
    }
    changed = incorporate_feedback(state, tasks)
    pending = {
        record["record_id"]
        for record in records
        if state[record["record_id"]]["revision_pending"]
    }
    revisions = changed | pending
    if not revisions:
        draft_count = count_review_comment_drafts(tasks)
        if draft_count:
            LOGGER.warning(
                "Found %d review-comment draft(s), but drafts are not applied. "
                "Submit them in Label Studio, then run sync again.",
                draft_count,
            )
        else:
            LOGGER.info("No new submitted review comments found.")
        return set()
    if not settings["llm_api_key"]:
        raise ValueError(
            "Set OPENAI_API_KEY in this project's .env file to apply feedback."
        )

    records_by_id = {record["record_id"]: record for record in records}
    llm = OpenAICompatibleClient(
        settings["llm_base_url"], settings["llm_api_key"], settings["llm_model"]
    )
    for record_id in revisions:
        record_state = state[record_id]
        record = records_by_id[record_id]
        if record_id in pending and record_id not in changed:
            record_state["revision"] += 1
        feedback = (
            record_state["feedback"]
            if record_id in pending
            else record_state["feedback"][previous_counts[record_id] :]
        )
        record_state["content"] = llm.revise_content(
            record["title"],
            record_state["content"],
            feedback,
        )
        record_state["revision_pending"] = False
    return revisions


def run_workflow(sync: bool) -> int:
    settings = load_settings()
    client = LabelStudioClient(
        settings["base_url"], settings["api_key"], settings["auth_scheme"]
    )
    records = load_records()
    state = load_state(records)
    label_config = LABEL_CONFIG_PATH.read_text(encoding="utf-8")
    project_id = client.get_or_create_project(settings["project_name"], label_config)
    tasks = client.list_tasks(project_id)

    if sync:
        updated = apply_feedback(state, records, tasks, settings)
        if updated:
            save_state(state)
            LOGGER.info(
                "Applied feedback and created updated records for %d record(s).",
                len(updated),
            )

    created = ensure_current_tasks(client, project_id, records, state, tasks)
    if not STATE_PATH.exists():
        save_state(state)

    LOGGER.info(
        "Project %d: created %d review task(s); %d task(s) already existed.",
        project_id,
        created,
        len(tasks),
    )
    return 0


def run_compose(action: str) -> int:
    command = [
        "docker",
        "compose",
        "-f",
        str(PROJECT_ROOT / "compose.yaml"),
        action,
    ]
    if action == "up":
        command.append("-d")
    result = subprocess.run(
        command,
        cwd=PROJECT_ROOT,
        check=False,
    )
    return result.returncode


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Manage the Label Studio record feedback loop."
    )
    parser.add_argument(
        "command",
        choices=("start", "stop", "seed", "sync"),
        help=(
            "start or stop Label Studio, create demo tasks, or apply submitted "
            "feedback and create revisions"
        ),
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    try:
        if args.command == "start":
            return run_compose("up")
        if args.command == "stop":
            return run_compose("stop")
        return run_workflow(sync=args.command == "sync")
    except (OSError, RuntimeError, ValueError) as error:
        LOGGER.error("%s", error)
        return 1


if __name__ == "__main__":
    sys.exit(main())
