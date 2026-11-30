import os
import google_auth_oauthlib.flow
import google.oauth2.credentials

# ── Configuration ──────────────────────────────────────────────
SCOPES = ["https://www.googleapis.com/auth/drive"]

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLIENT_SECRETS_FILE = os.path.join(PROJECT_ROOT, "client_secret.json")
TOKEN_FILE = os.path.join(PROJECT_ROOT, "token.json")

def main():
    if not os.path.exists(CLIENT_SECRETS_FILE):
        print(f"❌ Error: {CLIENT_SECRETS_FILE} not found!")
        print("Please download your OAuth 2.0 Client ID JSON from Google Cloud Console and save it as client_secret.json in the project folder.")
        return

    print("Opening browser for Google Login...")
    
    flow = google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file(
        CLIENT_SECRETS_FILE, SCOPES
    )
    
    # Force consent prompt and offline access to ensure a long-lived refresh token is returned
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")

    # Save the credentials (including the refresh token) for the main app to use
    with open(TOKEN_FILE, "w", encoding="utf-8") as token:
        token.write(creds.to_json())
        
    print(f"\n✅ Success! token.json has been created at {TOKEN_FILE}.")
    print("The system will now use this token to upload files directly to your Google Drive and generate QR codes.")
    print("\n⚠️ IMPORTANT NOTE ABOUT EXPIRATION:")
    print("If your Google Cloud OAuth Consent Screen is in 'Testing' mode, tokens expire every 7 days.")
    print("To make this token permanent:")
    print("1. Open: https://console.cloud.google.com/apis/credentials/consent")
    print("2. Click 'PUBLISH APP' (نشر التطبيق) to move out of Testing mode.")
    print("3. Run this script once. Your authorization will never expire!")

if __name__ == "__main__":
    main()
