"""
TDS Provisioning Backend
Receives Formspree webhook, provisions Atera + BitDefender, sends onboarding emails.
Deploy to Render.com as a Python web service.
"""

import os
import json
import base64
import smtplib
import requests
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from flask import Flask, request, jsonify

app = Flask(__name__)

# ── Config (set these as Environment Variables in Render) ─────────────────────
ATERA_API_KEY   = os.environ.get('ATERA_API_KEY',   '')
BDGZ_API_KEY    = os.environ.get('BDGZ_API_KEY',    '')
BDGZ_ACCESS_URL = os.environ.get('BDGZ_ACCESS_URL', '').rstrip('/')
GODADDY_KEY     = os.environ.get('GODADDY_KEY',     '')
GODADDY_SECRET  = os.environ.get('GODADDY_SECRET',  '')
NOTIFY_EMAIL    = os.environ.get('NOTIFY_EMAIL',    'support@totaldigitalsecurity.com')
SMTP_HOST       = os.environ.get('SMTP_HOST',       '')
SMTP_PORT       = int(os.environ.get('SMTP_PORT',   '587'))
SMTP_USER       = os.environ.get('SMTP_USER',       '')
SMTP_PASS       = os.environ.get('SMTP_PASS',       '')
WEBHOOK_SECRET  = os.environ.get('WEBHOOK_SECRET',  '')

ATERA_BASE = 'https://app.atera.com/api/v3'


# ── Health check ──────────────────────────────────────────────────────────────
@app.route('/', methods=['GET'])
def health():
    return jsonify({'status': 'TDS backend running'})


# ── Domain availability (called from form via fetch) ──────────────────────────
@app.route('/check-domain', methods=['GET'])
def check_domain():
    domain = request.args.get('domain', '').strip().lower()
    if not domain or '.' not in domain:
        return jsonify({'error': 'Invalid domain'}), 400

    try:
        res = requests.get(
            f'https://api.godaddy.com/v1/domains/available?domain={domain}',
            headers={
                'Authorization': f'sso-key {GODADDY_KEY}:{GODADDY_SECRET}',
                'Accept': 'application/json'
            },
            timeout=10
        )
        data = res.json()
        return jsonify({
            'domain':    domain,
            'available': data.get('available', False),
            'price':     data.get('price'),
            'currency':  data.get('currency', 'USD')
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── Main webhook (called by Formspree on each submission) ─────────────────────
@app.route('/provision', methods=['POST'])
def provision():
    data = request.get_json(silent=True) or request.form.to_dict()

    family_name  = data.get('family_name', '').strip()
    domain_name  = data.get('domain_name', '').strip()
    products     = data.get('products', '')
    members_raw  = data.get('members_data', '')
    primary_email = data.get('primary_email', '').strip()

    if not family_name:
        return jsonify({'error': 'Missing family_name'}), 400

    results = {
        'family':   family_name,
        'atera':    None,
        'bdgz':     None,
        'errors':   []
    }

    # ── 1. Atera: create customer ─────────────────────────────────────────────
    try:
        atera_result = atera_create_customer(family_name)
        results['atera'] = atera_result
    except Exception as e:
        results['errors'].append(f'Atera: {str(e)}')

    # ── 2. Atera: create installation package ────────────────────────────────
    if results['atera'] and results['atera'].get('customer_id'):
        try:
            pkg = atera_create_package(results['atera']['customer_id'], family_name)
            results['atera']['package'] = pkg
        except Exception as e:
            results['errors'].append(f'Atera package: {str(e)}')

    # ── 3. BitDefender: create company ────────────────────────────────────────
    if BDGZ_ACCESS_URL and BDGZ_API_KEY:
        try:
            bd_result = bdgz_create_company(family_name)
            results['bdgz'] = bd_result
        except Exception as e:
            results['errors'].append(f'BitDefender: {str(e)}')

    # ── 4. Send internal notification ─────────────────────────────────────────
    try:
        send_internal_notification(family_name, products, members_raw, results, domain_name)
    except Exception as e:
        results['errors'].append(f'Notification email: {str(e)}')

    # ── 5. Send member onboarding emails ──────────────────────────────────────
    install_link = None
    if results['atera'] and results['atera'].get('package'):
        install_link = results['atera']['package'].get('download_url')

    if install_link:
        try:
            send_member_emails(members_raw, family_name, install_link, domain_name)
        except Exception as e:
            results['errors'].append(f'Member emails: {str(e)}')

    status = 'success' if not results['errors'] else 'partial'
    return jsonify({'status': status, 'results': results})


# ── Atera helpers ─────────────────────────────────────────────────────────────
def atera_headers():
    return {
        'X-API-KEY': ATERA_API_KEY,
        'Accept':    'application/json',
        'Content-Type': 'application/json'
    }

def atera_create_customer(family_name):
    """Create a new customer in Atera. Returns customer_id and name."""
    payload = {
        'CustomerName': f'{family_name} Family',
        'BusinessNumber': '',
        'Domain': '',
        'Address': '',
        'City': '',
        'State': '',
        'Country': '',
        'Phone': '',
        'Fax': '',
        'Notes': 'Created via TDS intake form',
        'Links': '',
        'Longitude': 0,
        'Latitude': 0
    }
    res = requests.post(
        f'{ATERA_BASE}/customers',
        headers=atera_headers(),
        json=payload,
        timeout=15
    )
    res.raise_for_status()
    data = res.json()
    customer_id = data.get('ActionID') or data.get('CustomerID')
    return {
        'customer_id': customer_id,
        'customer_name': f'{family_name} Family'
    }

def atera_create_package(customer_id, family_name):
    """Create an agent installation package for the customer."""
    payload = {
        'PackageName':    f'{family_name} Family - Agent',
        'CustomerID':     customer_id,
        'Installer':      'MSI',
        'Silent':         True,
        'UseProxy':       False,
        'ProxyHost':      '',
        'ProxyPort':      0,
        'ProxyUser':      '',
        'ProxyPassword':  ''
    }
    res = requests.post(
        f'{ATERA_BASE}/agents/installationpackages',
        headers=atera_headers(),
        json=payload,
        timeout=15
    )
    res.raise_for_status()
    data = res.json()
    return {
        'package_id':    data.get('ActionID') or data.get('PackageID'),
        'download_url':  data.get('DownloadURL') or data.get('downloadURL') or data.get('url')
    }


# ── BitDefender helpers ───────────────────────────────────────────────────────
def bdgz_auth():
    token = base64.b64encode(f'{BDGZ_API_KEY}:'.encode()).decode()
    return {
        'Authorization': f'Basic {token}',
        'Content-Type':  'application/json'
    }

def bdgz_post(api_name, method, params=None):
    url = f'{BDGZ_ACCESS_URL}/v1.0/jsonrpc/{api_name}'
    payload = {
        'id':      'tds-provision',
        'jsonrpc': '2.0',
        'method':  method,
        'params':  params or {}
    }
    res = requests.post(url, headers=bdgz_auth(), json=payload, timeout=15)
    res.raise_for_status()
    result = res.json()
    if 'error' in result:
        raise Exception(result['error'].get('message', 'BDGZ error'))
    return result.get('result')

def bdgz_create_company(family_name):
    """Create a new company in BitDefender GravityZone."""
    result = bdgz_post('companies', 'createCompany', {
        'name':         f'{family_name} Family',
        'description':  'Created via TDS intake form',
        'type':         2  # 2 = Customer company
    })
    return {
        'company_id':   result,
        'company_name': f'{family_name} Family'
    }


# ── Email helpers ─────────────────────────────────────────────────────────────
def send_email(to, subject, html_body):
    if not SMTP_HOST or not SMTP_USER:
        print(f'[EMAIL SKIPPED] To: {to} | Subject: {subject}')
        return
    msg = MIMEMultipart('alternative')
    msg['Subject'] = subject
    msg['From']    = SMTP_USER
    msg['To']      = to
    msg.attach(MIMEText(html_body, 'html'))
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASS)
        server.sendmail(SMTP_USER, to, msg.as_string())

def send_internal_notification(family_name, products, members_raw, results, domain_name):
    atera   = results.get('atera') or {}
    bdgz    = results.get('bdgz') or {}
    errors  = results.get('errors') or []
    pkg     = atera.get('package') or {}

    error_block = ''
    if errors:
        error_block = f'<p style="color:#e74c3c"><strong>Errors:</strong><br>{"<br>".join(errors)}</p>'

    html = f"""
    <div style="font-family:sans-serif;max-width:600px;margin:0 auto">
      <div style="background:#0a0f1e;padding:20px 24px;border-radius:8px 8px 0 0">
        <p style="color:#60a5fa;font-size:11px;letter-spacing:.1em;text-transform:uppercase;margin:0">
          Total Digital Security
        </p>
        <h1 style="color:#f0f4ff;font-size:22px;margin:8px 0 0">New Client Provisioned</h1>
      </div>
      <div style="background:#f8f9fa;padding:24px;border-radius:0 0 8px 8px">
        <table style="width:100%;border-collapse:collapse;font-size:14px">
          <tr><td style="padding:6px 0;color:#666;width:160px">Family</td><td><strong>{family_name}</strong></td></tr>
          <tr><td style="padding:6px 0;color:#666">Products</td><td>{products}</td></tr>
          {f'<tr><td style="padding:6px 0;color:#666">Domain</td><td>{domain_name}</td></tr>' if domain_name else ''}
          <tr><td style="padding:6px 0;color:#666">Atera Customer ID</td><td>{atera.get("customer_id", "—")}</td></tr>
          <tr><td style="padding:6px 0;color:#666">Atera Install Link</td><td>{f'<a href="{pkg.get("download_url")}">{pkg.get("download_url","—")}</a>' if pkg.get("download_url") else "—"}</td></tr>
          <tr><td style="padding:6px 0;color:#666">BitDefender Company</td><td>{bdgz.get("company_id", "—")}</td></tr>
        </table>
        {error_block}
        <hr style="border:none;border-top:1px solid #ddd;margin:20px 0">
        <h3 style="font-size:14px;color:#333;margin:0 0 8px">Members</h3>
        <pre style="font-size:12px;background:#fff;padding:12px;border-radius:4px;border:1px solid #eee;overflow-x:auto">{members_raw}</pre>
      </div>
    </div>
    """
    send_email(NOTIFY_EMAIL, f'[TDS] New client: {family_name} Family', html)

def send_member_emails(members_raw, family_name, install_link, domain_name):
    """Parse the members_data text block and email each member with their install link."""
    if not members_raw or not install_link:
        return

    # Parse simple text format: "Member 1: Name\n  Email: addr\n  Mailbox: ..."
    current_name  = None
    current_email = None
    current_box   = None

    for line in members_raw.split('\n'):
        line = line.strip()
        if line.startswith('Member ') and ':' in line:
            # Send previous member's email if we have one
            if current_email and current_name:
                send_member_onboarding(current_email, current_name, family_name, install_link, domain_name, current_box)
            # Start new member
            current_name  = line.split(':', 1)[1].strip()
            current_email = None
            current_box   = None
        elif line.startswith('Email:'):
            current_email = line.split(':', 1)[1].strip()
            if current_email == 'not provided':
                current_email = None
        elif line.startswith('Mailbox:'):
            current_box = line.split(':', 1)[1].strip()

    # Send last member
    if current_email and current_name:
        send_member_onboarding(current_email, current_name, family_name, install_link, domain_name, current_box)

def send_member_onboarding(to_email, name, family_name, install_link, domain_name, mailbox=None):
    first_name = name.split(' ')[0]
    mailbox_block = ''
    if mailbox:
        mailbox_block = f"""
        <div style="background:#e8f4fd;border-left:3px solid #3498db;padding:12px 16px;margin:16px 0;border-radius:0 4px 4px 0">
          <p style="margin:0;font-size:13px;color:#2c3e50">
            <strong>Your private email address:</strong><br>
            <span style="font-size:16px;color:#1d4ed8">{mailbox}</span>
          </p>
        </div>"""

    html = f"""
    <div style="font-family:sans-serif;max-width:600px;margin:0 auto">
      <div style="background:#0a0f1e;padding:20px 24px;border-radius:8px 8px 0 0">
        <p style="color:#60a5fa;font-size:11px;letter-spacing:.1em;text-transform:uppercase;margin:0">
          Total Digital Security
        </p>
        <h1 style="color:#f0f4ff;font-size:22px;margin:8px 0 0">Welcome, {first_name}</h1>
      </div>
      <div style="background:#f8f9fa;padding:24px;border-radius:0 0 8px 8px;font-size:14px;color:#333;line-height:1.6">
        <p>You've been added to the <strong>{family_name} Family</strong> protection plan with Total Digital Security.</p>
        <p>Click the button below to install the security agent on your device. The process takes about 5 minutes and runs silently in the background.</p>
        <div style="text-align:center;margin:24px 0">
          <a href="{install_link}" style="background:#1d4ed8;color:#fff;padding:12px 28px;border-radius:8px;text-decoration:none;font-weight:500;font-size:15px">
            Install Protection Agent
          </a>
        </div>
        {mailbox_block}
        <p style="font-size:12px;color:#999;margin-top:24px">
          If you have any questions, reply to this email or contact support@totaldigitalsecurity.com
        </p>
      </div>
    </div>
    """
    send_email(to_email, f'Welcome to Total Digital Security — your protection setup', html)


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port)
