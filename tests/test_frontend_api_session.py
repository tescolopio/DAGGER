"""Run the browser API client's isolated session tests with the existing TypeScript compiler."""

from pathlib import Path
import subprocess


def test_frontend_api_session_recovery(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    compiled = tmp_path / "compiled"
    compilation = subprocess.run(
        [
            "node", str(root / "frontend/node_modules/typescript/bin/tsc"),
            str(root / "frontend/src/api.ts"),
            "--outDir", str(compiled), "--module", "commonjs",
            "--target", "ES2022", "--moduleResolution", "node", "--skipLibCheck",
            "--lib", "ES2022,DOM", "--strict",
        ],
        cwd=root, capture_output=True, text=True,
    )
    assert compilation.returncode == 0, compilation.stdout + compilation.stderr
    result = subprocess.run(
        ["node", str(root / "tests/frontend_api_session.cjs"), str(compiled)],
        cwd=root, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
