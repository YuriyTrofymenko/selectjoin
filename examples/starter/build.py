"""Generate model SQL in target/sql; use --overwrite to regenerate files."""

from selectjoin import build_project

if __name__ == "__main__":
    build_project(__file__, output="target/sql")
