import sqlite3
from app.database import create_db_and_tables

def upgrade():
    # 1. Add columns to labinfo
    conn = sqlite3.connect("lab_database.db")
    cursor = conn.cursor()
    try:
        cursor.execute("ALTER TABLE labinfo ADD COLUMN whatsapp_group_id VARCHAR")
        print("Added whatsapp_group_id to labinfo")
    except sqlite3.OperationalError:
        print("whatsapp_group_id already exists")
        
    try:
        cursor.execute("ALTER TABLE labinfo ADD COLUMN whatsapp_notify_enabled BOOLEAN DEFAULT 0")
        print("Added whatsapp_notify_enabled to labinfo")
    except sqlite3.OperationalError:
        print("whatsapp_notify_enabled already exists")

    conn.commit()
    conn.close()

    # 2. Create new tables (WhatsAppQueue, WhatsAppNotificationLog)
    create_db_and_tables()
    print("Created new tables via SQLModel metadata")

if __name__ == "__main__":
    upgrade()
