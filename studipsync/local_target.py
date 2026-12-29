"""Local filesystem sync target matching the DriveClient interface."""

from pathlib import Path
import shutil

from .sync_paths import sanitize_filename


class LocalFolderTarget:
    """Stores downloaded Stud.IP course files in a local folder structure."""

    def __init__(self, root_folder):
        self.root_folder = Path(root_folder).expanduser()
        self.root_folder.mkdir(parents=True, exist_ok=True)

    def ensure_course_folder(self, course_name):
        """Create and return the local subfolder for a Stud.IP course."""
        folder = self.root_folder / sanitize_filename(course_name)
        folder.mkdir(parents=True, exist_ok=True)
        return str(folder)

    def list_course_files(self, folder_path):
        """List existing files in a course folder using Drive-compatible dicts."""
        folder = Path(folder_path)
        if not folder.is_dir():
            return []
        files = []
        for item in sorted(folder.iterdir(), key=lambda p: p.name.casefold()):
            if item.is_file():
                files.append({"id": str(item.resolve()), "name": item.name})
        return files

    def upload(self, local_path, filename, _mime_type, parent_folder):
        """Copy a downloaded file into the course folder without clobbering."""
        folder = Path(parent_folder)
        folder.mkdir(parents=True, exist_ok=True)
        safe_name = sanitize_filename(filename)
        target_path = folder / safe_name

        if target_path.exists():
            stem = target_path.stem
            suffix = target_path.suffix
            counter = 2
            while target_path.exists():
                target_path = folder / f"{stem} ({counter}){suffix}"
                counter += 1

        shutil.copy2(local_path, target_path)
        return str(target_path.resolve())
