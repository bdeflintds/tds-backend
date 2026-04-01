"""
TDS Provisioning Backend
- Receives Formspree webhook
- Provisions Atera customer + install package
- Creates BitDefender GravityZone company
- Sends structured hit list to onboarding@totaldigitalsecurity.com
- Exposes /check-domain for GoDaddy availability check
"""

import os
import base64
import smtplib
import requests
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from flask import Flask, request, jsonify

app = Flask(__name__)

# ── Config ─────────────────────────────────────────────────────────────────────
ATERA_API_KEY   = os.environ.get('ATERA_API_KEY',   '')
BDGZ_API_KEY    = os.environ.get('BDGZ_API_KEY',    '')
BDGZ_ACCESS_URL = os.environ.get('BDGZ_ACCESS_URL', '').rstrip('/')
GODADDY_KEY     = os.environ.get('GODADDY_KEY',     '')
GODADDY_SECRET  = os.environ.get('GODADDY_SECRET',  '')
NOTIFY_EMAIL    = os.environ.get('NOTIFY_EMAIL',    'onboarding@totaldigitalsecurity.com')
SMTP_HOST       = os.environ.get('SMTP_HOST',       'smtp.office365.com')
SMTP_PORT       = int(os.environ.get('SMTP_PORT',   '587'))
SMTP_USER       = os.environ.get('SMTP_USER',       '')
SMTP_PASS       = os.environ.get('SMTP_PASS',       '')

ATERA_BASE = 'https://app.atera.com/api/v3'

DEVICE_ICONS = {
    'Desktop': '&#x1F5A5;',
    'Laptop':  '&#x1F4BB;',
    'Phone':   '&#x1F4F1;',
    'Tablet':  '&#x1F4F2;',
}


# ── Health check ───────────────────────────────────────────────────────────────
@app.route('/', methods=['GET'])
def health():
    return jsonify({'status': 'TDS backend running'})


# ── Domain availability ────────────────────────────────────────────────────────
@app.route('/check-domain', methods=['GET'])
def check_domain():
    domain = request.args.get('domain', '').strip().lower()
    if not domain or '.' not in domain:
        return jsonify({'error': 'Invalid domain'}), 400
    try:
        res = requests.get(
            'https://api.godaddy.com/v1/domains/available?domain=' + domain,
            headers={
                'Authorization': 'sso-key ' + GODADDY_KEY + ':' + GODADDY_SECRET,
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


# ── Main webhook ───────────────────────────────────────────────────────────────
@app.route('/provision', methods=['POST'])
def provision():
    data = request.get_json(silent=True) or request.form.to_dict()

    family_name   = data.get('family_name',         '').strip()
    domain_name   = data.get('domain_name',         '').strip()
    products_str  = data.get('products',            '')
    members_raw   = data.get('members_data',        '')
    primary_email = data.get('primary_email',       '').strip()
    ship_addr     = data.get('cbr_shipping_address','').strip()
    svc_addr      = data.get('cbr_service_address', '').strip()

    if not family_name:
        return jsonify({'error': 'Missing family_name'}), 400

    results = {'family': family_name, 'atera': None, 'bdgz': None, 'errors': []}

    # 1. Atera customer
    try:
        results['atera'] = atera_create_customer(family_name)
    except Exception as e:
        results['errors'].append('Atera customer: ' + str(e))

    # 2. Atera install package
    if results['atera'] and results['atera'].get('customer_id'):
        try:
            pkg = atera_create_package(results['atera']['customer_id'], family_name)
            results['atera']['package'] = pkg
        except Exception as e:
            results['errors'].append('Atera package: ' + str(e))

    # 3. BitDefender company
    if BDGZ_ACCESS_URL and BDGZ_API_KEY:
        try:
            results['bdgz'] = bdgz_create_company(family_name)
        except Exception as e:
            results['errors'].append('BitDefender: ' + str(e))

    # 4. Parse members
    members = parse_members(members_raw)

    # 5. Install link
    install_link = None
    if results['atera'] and results['atera'].get('package'):
        install_link = results['atera']['package'].get('download_url')

    # 6. Send hit list
    try:
        send_hit_list(
            family_name=family_name, products_str=products_str,
            members=members, domain_name=domain_name,
            primary_email=primary_email, ship_addr=ship_addr,
            svc_addr=svc_addr, atera=results['atera'],
            bdgz=results['bdgz'], install_link=install_link,
            errors=results['errors']
        )
    except Exception as e:
        results['errors'].append('Hit list email: ' + str(e))

    status = 'success' if not results['errors'] else 'partial'
    return jsonify({'status': status, 'results': results})


# ── Atera ──────────────────────────────────────────────────────────────────────
def atera_headers():
    return {'X-API-KEY': ATERA_API_KEY, 'Accept': 'application/json', 'Content-Type': 'application/json'}

def atera_create_customer(family_name):
    payload = {'CustomerName': family_name + ' Family', 'Notes': 'Created via TDS intake form'}
    res = requests.post(ATERA_BASE + '/customers', headers=atera_headers(), json=payload, timeout=15)
    res.raise_for_status()
    data = res.json()
    return {'customer_id': data.get('ActionID') or data.get('CustomerID'), 'customer_name': family_name + ' Family'}

def atera_create_package(customer_id, family_name):
    payload = {'PackageName': family_name + ' Family - Agent', 'CustomerID': customer_id, 'Installer': 'MSI', 'Silent': True}
    res = requests.post(ATERA_BASE + '/agents/installationpackages', headers=atera_headers(), json=payload, timeout=15)
    res.raise_for_status()
    data = res.json()
    return {'package_id': data.get('ActionID') or data.get('PackageID'), 'download_url': data.get('DownloadURL') or data.get('downloadURL') or data.get('url')}


# ── BitDefender ────────────────────────────────────────────────────────────────
def bdgz_auth():
    token = base64.b64encode((BDGZ_API_KEY + ':').encode()).decode()
    return {'Authorization': 'Basic ' + token, 'Content-Type': 'application/json'}

def bdgz_post(api_name, method, params=None):
    url = BDGZ_ACCESS_URL + '/v1.0/jsonrpc/' + api_name
    payload = {'id': 'tds', 'jsonrpc': '2.0', 'method': method, 'params': params or {}}
    res = requests.post(url, headers=bdgz_auth(), json=payload, timeout=15)
    res.raise_for_status()
    result = res.json()
    if 'error' in result:
        raise Exception(result['error'].get('message', 'BDGZ error'))
    return result.get('result')

def bdgz_create_company(family_name):
    result = bdgz_post('companies', 'createCompany', {'name': family_name + ' Family', 'description': 'Created via TDS intake form', 'type': 2})
    return {'company_id': result, 'company_name': family_name + ' Family'}


# ── Member parser ──────────────────────────────────────────────────────────────
def parse_members(raw):
    members = []
    current = None
    for line in (raw or '').split('\n'):
        line = line.strip()
        if not line:
            continue
        if line.startswith('Member ') and ':' in line:
            if current:
                members.append(current)
            current = {'name': line.split(':', 1)[1].strip(), 'email': '', 'mailbox': '', 'devices': []}
        elif current is None:
            continue
        elif line.startswith('Email:'):
            val = line.split(':', 1)[1].strip()
            current['email'] = '' if val == 'not provided' else val
        elif line.startswith('Mailbox:'):
            current['mailbox'] = line.split(':', 1)[1].strip()
        elif ':' in line and line.split(':')[0] in ('Desktop', 'Laptop', 'Phone', 'Tablet'):
            dtype, rest = line.split(':', 1)
            rest = rest.strip()
            notes = ''
            if '[' in rest:
                parts = rest.split('[', 1)
                rest = parts[0].strip()
                notes = parts[1].rstrip(']').strip()
            parts = rest.split(' ', 1)
            make = parts[0] if parts else ''
            model = parts[1] if len(parts) > 1 else ''
            current['devices'].append({'type': dtype, 'make': make, 'model': model, 'notes': notes})
    if current:
        members.append(current)
    return members


# ── Hit list email ─────────────────────────────────────────────────────────────
def send_hit_list(family_name, products_str, members, domain_name, primary_email,
                  ship_addr, svc_addr, atera, bdgz, install_link, errors):

    atera_id  = (atera or {}).get('customer_id', '')
    bdgz_id   = (bdgz  or {}).get('company_id',  '')
    pkg       = (atera or {}).get('package', {}) or {}
    dl_link   = pkg.get('download_url') or install_link

    total_devices = sum(len(m['devices']) for m in members)

    # error block
    error_block = ''
    if errors:
        items = ''.join('<li style="margin:3px 0">' + e + '</li>' for e in errors)
        error_block = '<div style="background:#fef2f2;border:1px solid #fecaca;border-radius:6px;padding:12px 16px;margin-bottom:20px"><p style="font-weight:600;color:#dc2626;font-size:13px;margin:0 0 6px">Provisioning errors &mdash; manual action required:</p><ul style="margin:0;padding-left:18px;color:#dc2626;font-size:12px">' + items + '</ul></div>'

    # product badges
    badges = ''
    for p in products_str.split(','):
        p = p.strip()
        if p:
            badges += '<span style="background:#eff6ff;color:#1d4ed8;border:1px solid #bfdbfe;border-radius:4px;padding:2px 8px;font-size:11px;font-weight:500;margin-right:5px;margin-bottom:4px;display:inline-block">' + p + '</span>'

    # install link block
    if dl_link:
        link_block = '<div style="background:#eff6ff;border:1px solid #bfdbfe;border-radius:6px;padding:12px 16px;margin-bottom:20px"><p style="font-size:12px;color:#1e40af;font-weight:600;margin:0 0 6px">Atera agent install link (send to applicable devices)</p><a href="' + dl_link + '" style="font-size:12px;color:#1d4ed8;word-break:break-all">' + dl_link + '</a></div>'
    else:
        link_block = '<div style="background:#fef9c3;border:1px solid #fde047;border-radius:6px;padding:12px 16px;margin-bottom:20px"><p style="font-size:12px;color:#854d0e;margin:0">&#x26A0; Atera install link not generated &mdash; create manually in Atera portal</p></div>'

    # CBR block
    cbr_block = ''
    if ship_addr:
        svc_line = svc_addr if (svc_addr and svc_addr != 'Same as shipping') else ship_addr
        cbr_block = '<div style="margin-bottom:20px"><p style="font-size:11px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:.06em;margin:0 0 8px">ControlOne CBR</p><table style="width:100%;border-collapse:collapse"><tr><td style="padding:8px 12px;background:#f9fafb;border:1px solid #e5e7eb;font-size:12px;color:#6b7280;width:140px;border-radius:4px 0 0 0">Shipping</td><td style="padding:8px 12px;border:1px solid #e5e7eb;border-left:none;font-size:13px;color:#111827">' + ship_addr + '</td></tr><tr><td style="padding:8px 12px;background:#f9fafb;border:1px solid #e5e7eb;border-top:none;font-size:12px;color:#6b7280">Service</td><td style="padding:8px 12px;border:1px solid #e5e7eb;border-left:none;border-top:none;font-size:13px;color:#111827">' + svc_line + '</td></tr></table></div>'

    # status row
    atera_ok = atera_id and str(atera_id) != ''
    bdgz_ok  = bdgz_id  and str(bdgz_id)  != ''
    atera_txt   = ('&#x2713; Customer #' + str(atera_id) + ' created') if atera_ok else '&#x26A0; Not created'
    bdgz_txt    = ('&#x2713; Company #' + str(bdgz_id) + ' created')   if bdgz_ok  else ('&#x26A0; Not created' if (BDGZ_ACCESS_URL and BDGZ_API_KEY) else 'Skipped')
    atera_color = '#16a34a' if atera_ok else '#dc2626'
    bdgz_color  = '#16a34a' if bdgz_ok  else '#6b7280'

    domain_cell = ''
    if domain_name:
        domain_cell = '<div style="flex:1;min-width:160px;border:1px solid #e5e7eb;border-radius:6px;padding:10px 14px"><p style="font-size:11px;color:#6b7280;margin:0 0 3px;text-transform:uppercase;letter-spacing:.05em;font-weight:600">Exchange Domain</p><p style="font-size:13px;color:#111827;margin:0;font-family:monospace">@' + domain_name + '</p></div>'

    status_row = '<div style="display:flex;gap:10px;margin-bottom:20px;flex-wrap:wrap"><div style="flex:1;min-width:160px;border:1px solid #e5e7eb;border-radius:6px;padding:10px 14px"><p style="font-size:11px;color:#6b7280;margin:0 0 3px;text-transform:uppercase;letter-spacing:.05em;font-weight:600">Atera</p><p style="font-size:13px;color:' + atera_color + ';margin:0;font-weight:500">' + atera_txt + '</p></div><div style="flex:1;min-width:160px;border:1px solid #e5e7eb;border-radius:6px;padding:10px 14px"><p style="font-size:11px;color:#6b7280;margin:0 0 3px;text-transform:uppercase;letter-spacing:.05em;font-weight:600">BitDefender</p><p style="font-size:13px;color:' + bdgz_color + ';margin:0;font-weight:500">' + bdgz_txt + '</p></div>' + domain_cell + '</div>'

    # member sections
    member_html = ''
    for i, m in enumerate(members, 1):
        rows = ''
        for d in m['devices']:
            note_html = ('<span style="color:#6b7280;font-size:11px;margin-left:6px">' + d['notes'] + '</span>') if d['notes'] else ''
            cbr_covered = 'CBR' in d.get('notes', '')
            needs_agent = d['type'] in ('Desktop', 'Laptop') or (d['type'] == 'Tablet' and 'sensitive' in d.get('notes','').lower())

            if needs_agent and not cbr_covered:
                if dl_link:
                    agent_cell = '<a href="' + dl_link + '" style="background:#1d4ed8;color:#fff;padding:3px 10px;border-radius:4px;text-decoration:none;font-size:11px;font-weight:500;white-space:nowrap">Install link</a>'
                else:
                    agent_cell = '<span style="color:#9ca3af;font-size:11px">Link pending</span>'
            elif cbr_covered:
                agent_cell = '<span style="color:#6b7280;font-size:11px">On CBR &mdash; no agent</span>'
            else:
                agent_cell = '<span style="color:#9ca3af;font-size:11px">No agent needed</span>'

            rows += '<tr><td style="padding:7px 12px;border-bottom:1px solid #f3f4f6;color:#374151;font-size:13px">' + d['type'] + '</td><td style="padding:7px 12px;border-bottom:1px solid #f3f4f6;color:#374151;font-size:13px">' + d['make'] + ' ' + d['model'] + note_html + '</td><td style="padding:7px 12px;border-bottom:1px solid #f3f4f6;text-align:right">' + agent_cell + '</td></tr>'

        if not rows:
            rows = '<tr><td colspan="3" style="padding:8px 12px;color:#9ca3af;font-size:12px;font-style:italic">No devices entered</td></tr>'

        mailbox_row = ''
        if m.get('mailbox'):
            mailbox_row = '<tr><td style="padding:5px 12px 8px;font-size:12px;color:#6b7280">New mailbox</td><td colspan="2" style="padding:5px 12px 8px;font-size:13px;color:#1d4ed8;font-family:monospace">' + m['mailbox'] + '</td></tr>'

        email_span = ('<span style="margin-left:10px;font-size:12px;color:#6b7280">' + m['email'] + '</span>') if m.get('email') else ''
        device_count = str(len(m['devices'])) + ' device' + ('' if len(m['devices']) == 1 else 's')

        member_html += '<div style="margin-bottom:16px;border:1px solid #e5e7eb;border-radius:8px;overflow:hidden"><div style="background:#f9fafb;padding:10px 14px;border-bottom:1px solid #e5e7eb;display:flex;justify-content:space-between;align-items:center"><div><span style="font-weight:600;font-size:14px;color:#111827">Member ' + str(i) + ': ' + m['name'] + '</span>' + email_span + '</div><span style="font-size:11px;color:#9ca3af">' + device_count + '</span></div><table style="width:100%;border-collapse:collapse"><thead><tr style="background:#f3f4f6"><th style="padding:6px 12px;text-align:left;font-size:10px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:.05em;width:100px">Type</th><th style="padding:6px 12px;text-align:left;font-size:10px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:.05em">Device</th><th style="padding:6px 12px;text-align:right;font-size:10px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:.05em;width:140px">Agent</th></tr></thead><tbody>' + rows + mailbox_row + '</tbody></table></div>'

    footer = ''
    if primary_email:
        footer = '<p style="font-size:12px;color:#6b7280;margin:0">Primary contact: <a href="mailto:' + primary_email + '" style="color:#1d4ed8">' + primary_email + '</a></p>'

    subject = '[TDS Onboarding] ' + family_name + ' Family \u2014 ' + str(len(members)) + ' member' + ('' if len(members)==1 else 's') + ', ' + str(total_devices) + ' device' + ('' if total_devices==1 else 's')

    html = '<!DOCTYPE html><html><body style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;background:#f3f4f6;margin:0;padding:20px"><div style="max-width:640px;margin:0 auto"><div style="background:#0a0f1e;border-radius:10px 10px 0 0;padding:20px 24px"><p style="color:#60a5fa;font-size:10px;letter-spacing:.12em;text-transform:uppercase;margin:0 0 6px">Total Digital Security</p><h1 style="color:#f0f4ff;font-size:22px;font-weight:600;margin:0">' + family_name + ' Family &mdash; Onboarding Hit List</h1><p style="color:#94a3b8;font-size:13px;margin:6px 0 0">' + str(len(members)) + ' member' + ('' if len(members)==1 else 's') + ' &middot; ' + str(total_devices) + ' device' + ('' if total_devices==1 else 's') + '</p></div><div style="background:#ffffff;border-radius:0 0 10px 10px;padding:24px;border:1px solid #e5e7eb;border-top:none">' + error_block + '<div style="margin-bottom:20px"><p style="font-size:11px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:.06em;margin:0 0 8px">Products</p><div>' + badges + '</div></div>' + status_row + link_block + cbr_block + '<p style="font-size:11px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:.06em;margin:0 0 12px">Plan Members</p>' + (member_html if member_html else '<p style="color:#9ca3af;font-size:13px;font-style:italic">No members found</p>') + '<div style="margin-top:20px;padding-top:16px;border-top:1px solid #f3f4f6">' + footer + '<p style="font-size:11px;color:#9ca3af;margin:6px 0 0">Generated automatically by the TDS onboarding system</p></div></div></div></body></html>'

    send_email(NOTIFY_EMAIL, subject, html)


# ── Email sender ───────────────────────────────────────────────────────────────
def send_email(to, subject, html_body):
    if not SMTP_HOST or not SMTP_USER:
        print('[EMAIL SKIPPED] To: ' + to + ' | ' + subject)
        return
    msg = MIMEMultipart('alternative')
    msg['Subject'] = subject
    msg['From']    = 'TDS Onboarding <' + SMTP_USER + '>'
    msg['To']      = to
    msg.attach(MIMEText(html_body, 'html'))
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(SMTP_USER, SMTP_PASS)
        server.sendmail(SMTP_USER, to, msg.as_string())
    print('[EMAIL SENT] To: ' + to + ' | ' + subject)


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port)
