# tests/test_dispatch_pin_line_scope.py
"""Line-scope checks for the manual workflow-dispatch pin.

Keep the `workflow run` pattern within one logical line after joining
backslash continuations, so adjacent YAML lines do not trip the pin while
real dispatch commands still do.
"""
import pytest

from tests.test_release_workflows import (
    RELEASE,
    assert_no_npm_workflow_dispatch,
    mutate_once,
)


def test_adjacent_working_directory_workflow_and_run_lines_pass_pin():
    """Adjacent YAML lines ending in 'workflow' and starting with 'run:' pass."""
    assert_no_npm_workflow_dispatch(RELEASE)
    marker = "      - name: Create GitHub Release\n"
    workflow_text = mutate_once(
        RELEASE,
        marker,
        "      - name: Install campaign packages\n"
        "        working-directory: workflow\n"
        "        run: npm ci --prefix campaign\n\n" + marker,
    )
    assert_no_npm_workflow_dispatch(workflow_text)


def test_one_line_gh_workflow_run_trips_pin():
    """A single-line gh workflow run command trips the pin."""
    step = (
        "      - name: Dispatch target\n"
        "        run: gh workflow run target.yml --ref main\n"
    )
    with pytest.raises(AssertionError, match="no workflow may dispatch any workflow"):
        assert_no_npm_workflow_dispatch(step)


def test_backslash_continued_workflow_run_trips_pin():
    """Backslash-continued workflow run commands still trip the pin."""
    cases = (
        (
            "      - name: Dispatch target\n"
            "        run: |\n"
            "          gh workflow run \\\n"
            "            target.yml --ref main\n"
        ),
        (
            "      - name: Dispatch target\n"
            "        run: |\n"
            "          gh workflow \\\n"
            "            run target.yml --ref main\n"
        ),
    )
    for step in cases:
        with pytest.raises(AssertionError, match="no workflow may dispatch any workflow"):
            assert_no_npm_workflow_dispatch(step)


def test_one_line_dispatch_inside_multiline_run_block_trips_pin():
    """A dispatch command on one line of a multi-line run block trips the pin."""
    step = (
        "      - name: Dispatch target\n"
        "        run: |\n"
        "          set -euo pipefail\n"
        "          gh workflow run target.yml --ref main\n"
        "          echo done\n"
    )
    with pytest.raises(AssertionError, match="no workflow may dispatch any workflow"):
        assert_no_npm_workflow_dispatch(step)


def test_horizontal_whitespace_between_workflow_and_run_trips_pin():
    """Tab or multiple spaces between workflow and run on one line trip the pin."""
    for separator in ("\t", "   "):
        step = (
            "      - name: Dispatch target\n"
            f"        run: gh workflow{separator}run target.yml --ref main\n"
        )
        with pytest.raises(AssertionError, match="no workflow may dispatch any workflow"):
            assert_no_npm_workflow_dispatch(step)


def test_other_dispatch_patterns_still_trip_pin():
    """Both API-based dispatch patterns still trip the pin."""
    cases = (
        (
            "      - name: Dispatch via script\n"
            "        run: |\n"
            "          await github.rest.actions.createWorkflowDispatch({\n"
            "            workflow_id: 'target.yml', ref: 'main'\n"
            "          });\n"
        ),
        (
            "      - name: Dispatch via REST\n"
            "        run: gh api -X POST repos/example/repo/actions/workflows/target.yml/dispatches -f ref=main\n"
        ),
    )
    for step in cases:
        with pytest.raises(AssertionError, match="no workflow may dispatch any workflow"):
            assert_no_npm_workflow_dispatch(step)
