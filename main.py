import os
import base64
import json
from dotenv import load_dotenv
from groq import Groq, RateLimitError

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
import gspread

from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
import pickle
import time

# -----------------------------------------------------------------------------
# Chargement des variables d'environnement
# -----------------------------------------------------------------------------
load_dotenv()

GROQ_KEY = os.getenv("GROQ_API_KEY")
SHEET_ID = os.getenv("SHEET_ID")
SERVICE_ACCOUNT_FILE = os.getenv("GOOGLE_SERVICE_ACCOUNT")  # service_account.json


# -----------------------------------------------------------------------------
# Gmail API
# -----------------------------------------------------------------------------
def get_gmail_service():
    creds = None
    token_path = "token_gmail.pickle"
    scopes = ["https://www.googleapis.com/auth/gmail.readonly"]

    if os.path.exists(token_path):
        with open(token_path, "rb") as token:
            creds = pickle.load(token)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                os.getenv("GMAIL_CLIENT_SECRET"), scopes
            )
            creds = flow.run_local_server(port=0)

        with open(token_path, "wb") as token:
            pickle.dump(creds, token)

    return build("gmail", "v1", credentials=creds)


gmail_service = get_gmail_service()


# -----------------------------------------------------------------------------
# Google Sheets API
# -----------------------------------------------------------------------------
sheet_scopes = ["https://www.googleapis.com/auth/spreadsheets"]
gs_creds = Credentials.from_service_account_file(SERVICE_ACCOUNT_FILE, scopes=sheet_scopes)
gs_client = gspread.authorize(gs_creds)
sheet = gs_client.open_by_key(SHEET_ID)


# -----------------------------------------------------------------------------
# Lecture des mails Gmail
# -----------------------------------------------------------------------------
def fetch_emails(max_results=50):
    results = gmail_service.users().messages().list(
        userId='me',
        maxResults=max_results
    ).execute()

    messages = results.get('messages', [])
    tickets = []

    for msg in messages:
        data = gmail_service.users().messages().get(
            userId='me',
            id=msg['id'],
            format='full'
        ).execute()

        headers = data["payload"]["headers"]
        subject = next((h["value"] for h in headers if h["name"] == "Subject"), "")

        payload = data["payload"]
        body = ""

        if "parts" in payload:
            for part in payload["parts"]:
                if part.get("mimeType") == "text/plain":
                    body_data = part["body"].get("data", "")
                    if body_data:
                        body = base64.urlsafe_b64decode(body_data).decode("utf-8", errors="ignore")
        else:
            body_data = payload["body"].get("data", "")
            if body_data:
                body = base64.urlsafe_b64decode(body_data).decode("utf-8", errors="ignore")

        tickets.append({"subject": subject, "body": body})

    return tickets


# -----------------------------------------------------------------------------
# Appel à Groq avec llama-3.1-8b-instant
# -----------------------------------------------------------------------------
client = Groq(api_key=GROQ_KEY)

with open("context.txt", encoding="utf-8") as f:
    CONTEXT = f.read()

with open("prompt.txt", encoding="utf-8") as f:
    PROMPT_TEMPLATE = f.read()


def analyze_ticket(ticket):
    prompt = PROMPT_TEMPLATE.format(
        subject=ticket["subject"],
        body=ticket["body"]
    )

    while True:
        try:
            response = client.chat.completions.create(
                model="llama-3.1-8b-instant",  # <-- modèle actif
                temperature=0,
                messages=[
                    {"role": "system", "content": CONTEXT},
                    {"role": "user", "content": prompt}
                ]
            )

            raw = response.choices[0].message.content
            return json.loads(raw)

        except RateLimitError as e:
            wait_time = 20
            try:
                msg = str(e)
                if "try again in" in msg:
                    wait_time = float(msg.split("try again in")[1].split("s")[0])
            except:
                pass

            print(f"⚠️ Rate limit atteint, attente de {wait_time} secondes...")
            time.sleep(wait_time)

        except Exception as err:
            print("Erreur JSON :", err)
            return {
                "categorie": "Inconnu",
                "urgence": "Modérée",
                "synthese": ticket["body"][:120]
            }


# -----------------------------------------------------------------------------
# Mise à jour du Google Sheet
# -----------------------------------------------------------------------------
def update_sheet(analysis, ticket):
    categorie = analysis["categorie"]

    try:
        worksheet = sheet.worksheet(categorie)
    except gspread.WorksheetNotFound:
        worksheet = sheet.add_worksheet(title=categorie, rows="1000", cols="10")

    worksheet.append_row([
        ticket["subject"],
        analysis["urgence"],
        analysis["synthese"]
    ])


# -----------------------------------------------------------------------------
# Programme principal
# -----------------------------------------------------------------------------

def main():
    print("Lecture des e-mails...")
    tickets = fetch_emails()
    total = len(tickets)
    time.sleep(1)
    print(f"{total} e-mails récupérés.")

    for idx, t in enumerate(tickets, start=1):
        print(f"Analyse ({idx}/{total}) : {t['subject']}")
        analysis = analyze_ticket(t)
        update_sheet(analysis, t)

    print("Terminé")


if __name__ == "__main__":
    main()
