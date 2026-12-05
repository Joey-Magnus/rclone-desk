#!/bin/sh
# Launcher installed as /usr/bin/rclone-desk
exec /usr/bin/python3 -I -c 'import sys; sys.path.insert(0, "/usr/lib/rclone-desk"); from rclone_desk.app import main; sys.exit(main())' "$@"
