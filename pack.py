
import os

IGNORE_DIRS = {
    '.git', 'venv', '.venv', 'env',
    '__pycache__', '.pytest_cache', '.mypy_cache',
    'node_modules', 'dist', 'build', 'logs',
    '.idea', '.vscode', '.next', '.nuxt',
    'coverage', '.cache', 'site-packages'
}

IGNORE_FILES = {
    'pack.py',
    'project_context.txt',
    'package-lock.json',
    'yarn.lock',
    'pnpm-lock.yaml',
    'poetry.lock'
}

ALLOWED_EXTS = {
    # Python
    '.py', '.pyi',

    # JavaScript / TypeScript
    '.js', '.jsx', '.ts', '.tsx',

    # Frontend
    '.html', '.htm', '.css', '.scss', '.sass',

    # Config / Data
    '.json', '.toml', '.yaml', '.yml',
    '.ini', '.cfg', '.xml', '.sql',

    # Documentation
    '.txt', '.md', '.rst',

    # Other useful files
    '.sh', '.bat', '.ps1', '.vue', '.svelte',
    '.env.example'
}

output_file = 'project_context.txt'


def should_ignore_file(filename):
    return filename in IGNORE_FILES


def build_tree(start_path='.'):
    lines = ["PROJECT FOLDER TREE:", "."]

    for root, dirs, files in os.walk(start_path):
        dirs[:] = sorted(
            d for d in dirs
            if d not in IGNORE_DIRS
        )

        level = root.replace(start_path, '', 1).count(os.sep)
        indent = '│   ' * level

        if root != start_path:
            lines.append(
                f"{'│   ' * (level - 1)}├── {os.path.basename(root)}/"
            )

        for file in sorted(files):
            if should_ignore_file(file):
                continue

            ext = os.path.splitext(file)[1].lower()

            if ext in ALLOWED_EXTS:
                lines.append(f"{indent}├── {file}")

    return "\n".join(lines)


file_count = 0

with open(output_file, 'w', encoding='utf-8') as out:

    # 1. Write complete folder tree
    out.write(build_tree() + "\n\n")

    out.write("=" * 70 + "\n")
    out.write("PROJECT FILE CONTENTS\n")
    out.write("=" * 70 + "\n")

    # 2. Export all allowed files
    for root, dirs, files in os.walk('.'):
        dirs[:] = sorted(
            d for d in dirs
            if d not in IGNORE_DIRS
        )

        for file in sorted(files):

            if should_ignore_file(file):
                continue

            ext = os.path.splitext(file)[1].lower()

            if ext not in ALLOWED_EXTS:
                continue

            path = os.path.join(root, file)

            out.write(f"\n{'=' * 70}\n")
            out.write(f"FILE: {path}\n")
            out.write(f"{'=' * 70}\n\n")

            try:
                with open(path, 'r', encoding='utf-8') as f:
                    out.write(f.read())
                    out.write("\n")

                file_count += 1

            except (UnicodeDecodeError, OSError) as e:
                out.write(f"[Skipped: {e}]\n")


size_kb = os.path.getsize(output_file) / 1024

print("\n" + "=" * 50)
print("PROJECT EXPORT SUCCESSFUL!")
print("=" * 50)
print(f"Total files exported: {file_count}")
print(f"Output file: {output_file}")
print(f"File size: {size_kb:.2f} KB")
print("=" * 50)
