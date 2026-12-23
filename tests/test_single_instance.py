import subprocess
import sys
import textwrap

from utils import single_instance


def test_second_process_cannot_take_a_held_lock(tmp_path):
    lock = tmp_path / "bot.lock"
    assert single_instance.acquire(str(lock)) is True

    probe = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(single_instance.__file__).rsplit("utils", 1)[0]!r})
        from utils import single_instance
        print("ACQUIRED" if single_instance.acquire({str(lock)!r}) else "REFUSED")
    """)
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=60
    )
    assert result.stdout.strip() == "REFUSED", f"stdout={result.stdout} stderr={result.stderr}"
