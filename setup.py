"""Bundle the canonical public workflow guides in binary distributions."""

import shutil
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py


class BuildPy(build_py):
    """Copy public skill resources without maintaining a second source tree."""

    def _skill_files(self) -> list[Path]:
        """Return canonical skill files excluding symlinks and bytecode caches."""
        source = Path(__file__).parent / "skills"
        if not source.is_dir():
            return []
        return sorted(
            path
            for path in source.rglob("*")
            if path.is_file()
            and not path.is_symlink()
            and "__pycache__" not in path.parts
            and path.suffix != ".pyc"
        )

    def get_outputs(self, include_bytecode: bool = True) -> list[str]:
        """Report copied ``dpdispatcher/_skills`` files as build outputs."""
        outputs = super().get_outputs(include_bytecode)
        source = Path(__file__).parent / "skills"
        destination = Path(self.build_lib) / "dpdispatcher" / "_skills"
        outputs.extend(
            str(destination / path.relative_to(source)) for path in self._skill_files()
        )
        return outputs

    def run(self) -> None:
        """Build Python modules and include the version-matched guides."""
        super().run()
        destination = Path(self.build_lib) / "dpdispatcher" / "_skills"
        if destination.exists():
            shutil.rmtree(destination)
        source = Path(__file__).parent / "skills"
        if not source.is_dir():
            raise FileNotFoundError(f"Missing bundled skills directory: {source}")
        for path in self._skill_files():
            target = destination / path.relative_to(source)
            self.mkpath(str(target.parent))
            self.copy_file(str(path), str(target))


setup(cmdclass={"build_py": BuildPy})
