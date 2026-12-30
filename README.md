# HelpDesk
Multi-organization IT ticketing (Flask, SQLite/MySQL) with user, technician and admin sign-in, round-robin ticket assignment and priority-ordered queues.

## Run locally
pip install -r requirements.txt
cp .env.example .env
python app.py

## Deploy (PythonAnywhere)
1. Upload the folder, then `pip install --user -r requirements.txt`.
2. Create `.env` with APP_ENV=production, a long random SECRET_KEY, a strong ADMIN_PASSWORD, COOKIE_SECURE=1.
3. Web tab: new app, manual configuration. In the WSGI file:
   import sys; sys.path.insert(0, "/home/YOURNAME/HelpDesk_Service_Platform")
   from app import app as application
4. Reload, sign in as admin, add technicians.
