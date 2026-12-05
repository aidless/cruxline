"""CLI 的 --traces 必须能吃仓库自带的那份语料。

发现路径：`scripts/e2e.py` 第一次真跑 `cruxline judge --traces data/traces.jsonl`
直接抛 `json.decoder.JSONDecodeError: Extra data: line 2 column 1` ——
CLI 把整个文件当一份 JSON 读，而 `data/traces.jsonl` 是一行一条。
单元测试全绿是因为它们喂 fixtures.TRACES（内存对象），从没走过文件。
"""
from __future__ import annotations

import json
from dataclasses import asdict

import pytest

from cruxline import fixtures
from cruxline.cli import main


def _write_jsonl(path, n: int = 2):
    path.write_text(
        "\n".join(json.dumps(asdict(t)) for t in fixtures.TRACES[:n]) + "\n",
        encoding="utf-8",
    )


def _write_json_array(path, n: int = 2):
    path.write_text(json.dumps([asdict(t) for t in fixtures.TRACES[:n]]), encoding="utf-8")


def test_judge_accepts_jsonl(tmp_path, capsys):
    p = tmp_path / "traces.jsonl"
    _write_jsonl(p)
    code = main(["judge", "--traces", str(p), "--db", str(tmp_path / "c.db")])
    out = capsys.readouterr().out
    assert code == 0
    assert "通过率" in out


def test_judge_still_accepts_json_array(tmp_path, capsys):
    """正对照：老的 JSON 数组文件不能被这次改动弄坏。"""
    p = tmp_path / "traces.json"
    _write_json_array(p)
    assert main(["judge", "--traces", str(p), "--db", str(tmp_path / "c.db")]) == 0
    assert "通过率" in capsys.readouterr().out


def test_repo_corpus_is_readable_by_the_cli(tmp_path, capsys):
    """仓库自带的 60 条实录必须能直接被 CLI 判定（这条才是 e2e 抓到的那个坑）。"""
    from pathlib import Path
    corpus = Path(__file__).resolve().parents[1] / "data" / "traces.jsonl"
    if not corpus.exists():
        pytest.skip(
            f"缺少 {corpus}；这批轨迹是 60 条真实 agent 会话（`~/.dsh/sessions` 导出，"
            "含生产内容，不随仓库发布）：cd cruxline && python3 scripts/export_dsh_traces.py")
    assert main(["judge", "--traces", str(corpus), "--db", str(tmp_path / "c.db")]) == 0
    out = capsys.readouterr().out
    assert "通过率" in out
    assert out.count("PASS") + out.count("FAIL") >= 60


def test_empty_traces_exits_2_without_traceback(tmp_path, capsys):
    """空文件不是「0 条全过」，也不该除零抛 traceback（Q3 边界实测）。"""
    p = tmp_path / "empty.jsonl"
    p.write_text("", encoding="utf-8")
    code = main(["judge", "--traces", str(p), "--db", str(tmp_path / "c.db")])
    err = capsys.readouterr().err
    assert code == 2
    assert "没有可判定的轨迹" in err
