import sqlite3
import os

DB_PATH = "lab_database.db"

def migrate():
    print("Checking for Google Drive columns...")
    
    if not os.path.exists(DB_PATH):
        print(f"Error: {DB_PATH} not found.")
        return

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    try:
        # Check patient table columns
        cursor.execute("PRAGMA table_info(patient);")
        patient_cols = [column[1] for column in cursor.fetchall()]

        if "gdrive_folder_id" not in patient_cols:
            print("Adding 'gdrive_folder_id' column to 'patient' table...")
            cursor.execute("ALTER TABLE patient ADD COLUMN gdrive_folder_id TEXT DEFAULT NULL;")
            conn.commit()
            print("Migration successful: 'gdrive_folder_id' column added to patient.")
        else:
            print("Migration skipped: 'gdrive_folder_id' already exists in patient.")

        # Check patientvisit table columns
        cursor.execute("PRAGMA table_info(patientvisit);")
        visit_cols = [column[1] for column in cursor.fetchall()]

        if "gdrive_file_id" not in visit_cols:
            print("Adding 'gdrive_file_id' column to 'patientvisit' table...")
            cursor.execute("ALTER TABLE patientvisit ADD COLUMN gdrive_file_id TEXT DEFAULT NULL;")
            conn.commit()
            print("Migration successful: 'gdrive_file_id' column added to patientvisit.")
        else:
            print("Migration skipped: 'gdrive_file_id' already exists in patientvisit.")

        # Ensure GDRIVE_ROOT_FOLDER_ID is present in .env
        env_path = ".env"
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                env_text = f.read()
            if "GDRIVE_ROOT_FOLDER_ID" not in env_text:
                with open(env_path, "a", encoding="utf-8") as f:
                    f.write("\n# Google Drive Integration\nGDRIVE_ROOT_FOLDER_ID=https://drive.google.com/drive/folders/1rXfQ6qezsvnS0EpwrJ7r3wclYayQD6zC?usp=drive_link\n")
                print("Appended GDRIVE_ROOT_FOLDER_ID to .env.")
            
    except Exception as e:
        print(f"Migration failed: {e}")
        conn.rollback()
    
    finally:
        conn.close()

if __name__ == "__main__":
    migrate()
