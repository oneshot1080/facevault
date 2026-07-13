# src/Backend/sync_demo_cli.py
import sys
from pathlib import Path

# Adjust path to find facevault package
sys.path.append(str(Path(__file__).parent))

from facevault.db.database import init_db, get_session
from facevault.engine.face_engine import FaceEngine
from facevault.engine.sync_demo import merge_demo_to_main

def main():
    print("Initializing database...")
    init_db()
    session = get_session()

    print("Initializing AI Face Engine...")
    engine = FaceEngine()
    engine.initialize()

    print("\nStarting synchronization from Downloads/DEMO to Downloads/TONG_HOP_ANH...")
    
    def progress_callback(processed, total, status_message):
        print(f"[{processed}/{total}] {status_message}")

    try:
        res = merge_demo_to_main(session, engine, progress_cb=progress_callback)
        if res.get("status") == "success":
            print("\nSync completed successfully!")
            print(f"  Moved files: {res.get('moved_files')}")
            print(f"  Skipped duplicate files: {res.get('skipped_files')}")
            print(f"  Resolved name collisions: {res.get('collisions_resolved')}")
        else:
            print(f"\nSync failed: {res.get('message')}")
    except Exception as e:
        print(f"\nAn error occurred during sync: {e}")
    finally:
        session.close()

if __name__ == "__main__":
    main()
