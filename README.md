# TDS Provisioning Backend

Receives Formspree webhook submissions and automatically provisions:
- Atera: creates customer + generates agent installation package
- BitDefender GravityZone: creates matching company
- Emails: sends internal notification + per-member onboarding emails with install links
- GoDaddy: checks domain availability (called directly from the intake form)

---

## Deploy to Render.com (free)

### 1. Put these files in a GitHub repo
Create a new GitHub repo called `tds-backend` and push these three files:
- app.py
- requirements.txt
- Procfile

### 2. Create a Render Web Service
1. Go to render.com and sign up (free)
2. New → Web Service → connect your GitHub repo
3. Settings:
   - Runtime: Python
   - Build command: `pip install -r requirements.txt`
   - Start command: `gunicorn app:app`
   - Instance type: Free

### 3. Set Environment Variables in Render
Under your service → Environment, add these:

| Key | Value |
|-----|-------|
| ATERA_API_KEY | your Atera API key |
| BDGZ_API_KEY | your BitDefender API key |
| BDGZ_ACCESS_URL | your GravityZone access URL (from My Account → Control Center API) |
| GODADDY_KEY | your GoDaddy API key |
| GODADDY_SECRET | your GoDaddy API secret |
| NOTIFY_EMAIL | support@totaldigitalsecurity.com |
| SMTP_HOST | smtp.gmail.com (or your mail provider) |
| SMTP_PORT | 587 |
| SMTP_USER | your sending email address |
| SMTP_PASS | your email app password |

### 4. Get your backend URL
After deployment Render gives you a URL like:
`https://tds-backend-xxxx.onrender.com`

### 5. Connect Formspree webhook
In Formspree → your form → Integrations → Webhooks:
- Add webhook URL: `https://tds-backend-xxxx.onrender.com/provision`
- Formspree will POST the full form data to this URL on every submission

### 6. Update the intake form for domain checking
In index.html, find the domain name field and add this after it to enable
live domain availability checking via the backend:

```js
// Add this to the domain-name input's oninput handler:
checkDomainAvailability(this.value);

// Add this function to the script:
function checkDomainAvailability(domain) {
  if (!domain || !domain.includes('.')) {
    document.getElementById('domain-status').innerHTML = '';
    return;
  }
  clearTimeout(window._domainTimer);
  document.getElementById('domain-status').innerHTML =
    '<span style="color:var(--t2);font-size:11px">Checking…</span>';
  window._domainTimer = setTimeout(function() {
    fetch('https://tds-backend-xxxx.onrender.com/check-domain?domain=' + encodeURIComponent(domain))
      .then(r => r.json())
      .then(d => {
        var el = document.getElementById('domain-status');
        if (d.available) {
          el.innerHTML = '<span style="color:#34d399;font-size:11px">✓ Available</span>';
        } else {
          el.innerHTML = '<span style="color:#f87171;font-size:11px">✗ Already taken</span>';
        }
      })
      .catch(() => {
        document.getElementById('domain-status').innerHTML = '';
      });
  }, 600);
}
```

And add `<div id="domain-status" style="margin-top:4px"></div>` after the domain input field.

---

## Endpoints

- `GET /` — health check
- `GET /check-domain?domain=example.com` — GoDaddy availability check
- `POST /provision` — receives Formspree webhook, runs full provisioning chain

---

## Next steps (future)
- Pax8 company creation + Exchange license assignment
- GoDaddy DNS record creation for Exchange
- Microsoft Graph API for mailbox provisioning
- Per-device install link generation in onboarding emails
