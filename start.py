import sys

if sys.version_info < (3, 12):
    raise SystemExit("Python 3.12 이상이 필요합니다.")

from backend.app.launcher import main

if __name__ == "__main__":
    raise SystemExit(main())
