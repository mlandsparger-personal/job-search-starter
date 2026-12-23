// @ts-check
const { test, expect } = require('@playwright/test');

test.describe.serial('Job Search Command Center E2E Quality Gates', () => {
  test('1. First-run setup modal auto-launches and shows built-in AI & security guardrails', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));

    await page.goto('/');
    const modal = page.locator('#firstRunSetupModal');
    await expect(modal).toBeVisible();
    await expect(modal).toContainText('New Install Detected');
    await expect(modal).toContainText('Built-In Security & AI Guardrails');
    await expect(modal).toContainText('Anti-Hallucination & Prompt-Injection Guardrails');
    expect(pageErrors).toEqual([]);
  });

  test('2. 5-step Setup Wizard imports resume to Markdown, auto-fills profile, and clears first-run modal', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));

    await page.goto('/');
    await expect(page.locator('#firstRunSetupModal')).toBeVisible();
    await page.getByRole('button', { name: /Start 5-Step Guided Setup/i }).click();
    await expect(page.locator('#viewSetup')).toBeVisible();

    await page.locator('#setup-pill-2').click();
    await expect(page.locator('#setupStep-2')).toBeVisible();

    const syntheticResume = [
      'Jordan Taylor',
      'jordan.taylor@example.org | 555-234-5678 | Denver, CO',
      '',
      'Professional Summary',
      'Senior Reliability and Quality Engineering leader focused on Playwright automation, CI/CD release gates, and OpenTelemetry observability.',
      '',
      'Core Competencies',
      '- Playwright E2E, CI/CD Release Gates, Risk-Based QA Strategy',
      '- Kubernetes, Terraform, OpenTelemetry, Grafana',
      '',
      'Professional Experience',
      'Staff Site Reliability Engineer | Apex Cloud',
      '2022 - Present',
      '- Architected automated deployment quality gates across 40 microservices, reducing incidents by 42%.',
      '- Partnered with customer onboarding teams to validate staging migrations before launch.',
      '',
      'Lead QA Engineer | Northstar EdTech',
      '2018 - 2022',
      '- Shipped Playwright browser E2E and API contract test suites across core partner sync workflows.',
      '- Mentored 4 engineers on exploratory testing and release readiness scorecards.',
    ].join('\n');

    await page.locator('#setupResumeFileInput').setInputFiles({
      name: 'jordan_taylor_resume.txt',
      mimeType: 'text/plain',
      buffer: Buffer.from(syntheticResume, 'utf-8'),
    });

    await expect(page.locator('#setupImportResultBar')).toBeVisible();
    await expect(page.locator('#setupImportResultText')).toContainText('Imported jordan_taylor_resume.txt');
    await expect(page.locator('#setupMasterEditor')).toHaveValue(/Apex Cloud/);
    await expect(page.locator('#preview-setupMasterEditor')).toContainText('Jordan Taylor');
    await expect(page.locator('#preview-setupMasterEditor')).toContainText('Apex Cloud');

    await expect(page.locator('#btnApplyDetectedCand')).toBeVisible();
    await page.locator('#btnApplyDetectedCand').click();

    await page.locator('#setup-pill-1').click();
    await expect(page.locator('#setupStep-1')).toBeVisible();
    await expect(page.locator('#setupCandName')).toHaveValue('Jordan Taylor');
    await expect(page.locator('#setupCandEmail')).toHaveValue('jordan.taylor@example.org');

    await page.locator('#setupStep-1').getByRole('button', { name: /Save Profile & Continue/i }).click();
    await expect(page.locator('#setupStep-2')).toBeVisible();
    await expect(page.locator('#setupMasterEditor')).toHaveValue(/Apex Cloud/);

    await page.locator('#setupStep-2').getByRole('button', { name: /Save Resume & Continue/i }).click();
    await expect(page.locator('#setupStep-3')).toBeVisible();

    await page.reload();
    await expect(page.locator('#firstRunSetupModal')).toBeHidden();
    await expect(page.locator('#brandLogoMonogram')).toHaveText('JT');
    expect(pageErrors).toEqual([]);
  });

  test('3. Application lifecycle: create app, click pipeline card to open workspace, and delete via card action', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));

    await page.goto('/');
    await page.locator('#nav-new').click();
    await expect(page.locator('#viewNew')).toBeVisible();

    await page.locator('#newCompany').fill('Acme Observability');
    await page.locator('#newRole').fill('Lead Quality Engineer');
    await page.locator('#newJd').fill(
      'We need a hands-on Lead Quality Engineer to own Playwright browser E2E release gates, ' +
      'CI/CD automation, OpenTelemetry telemetry feedback loops, and mentoring QA engineers.'
    );
    await page.getByRole('button', { name: /Create Application Workspace/i }).click();

    await expect(page.locator('#viewApp')).toBeVisible({ timeout: 25000 });
    await expect(page.locator('#wsCompanyName')).toContainText('Acme Observability');

    await page.locator('#nav-pipeline').click();
    await expect(page.locator('#viewPipeline')).toBeVisible();
    const card = page.locator('#pipelineCardsGrid .pipeline-job-card', { hasText: 'Acme Observability' });
    await expect(card).toBeVisible();

    // Verify Sidebar Application Search filters by company / job title & clears cleanly
    await page.locator('#sidebarAppSearch').fill('Lead Quality');
    await expect(page.locator('#appList')).toContainText('Acme Observability');
    await expect(page.locator('#sidebarSearchCount')).toBeVisible();
    await page.locator('#sidebarAppSearch').fill('NoSuchEmployerXYZ');
    await expect(page.locator('#appList')).not.toContainText('Acme Observability');
    await page.locator('#btnClearSidebarSearch').click();
    await expect(page.locator('#appList')).toContainText('Acme Observability');

    // Verify Pipeline Top Search syncs with Manage Pipeline search & clears cleanly
    await page.locator('#pipelineTopSearchInput').fill('Acme Quality');
    await expect(page.locator('#pipelineSearchInput')).toHaveValue('Acme Quality');
    await expect(card).toBeVisible();
    await page.locator('#pipelineTopSearchInput').fill('NoSuchEmployerXYZ');
    await expect(card).toHaveCount(0);
    await page.locator('#btnClearPipelineTopSearch').click();
    await expect(page.locator('#pipelineSearchInput')).toHaveValue('');
    await expect(card).toBeVisible();

    await card.click();
    await expect(page.locator('#viewApp')).toBeVisible();
    await expect(page.locator('#wsCompanyName')).toContainText('Acme Observability');

    await page.locator('#nav-pipeline').click();
    await expect(card).toBeVisible();
    page.once('dialog', (dialog) => dialog.accept());
    await card.getByRole('button', { name: /Delete application/i }).click();

    await expect(card).toHaveCount(0);
    await expect(page.locator('#appList')).not.toContainText('Acme Observability');
    expect(pageErrors).toEqual([]);
  });

  test('4. Configurable State Work Search preset updates report headings cleanly', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));

    await page.goto('/');
    await page.locator('#nav-report').click();
    await expect(page.locator('#viewReport')).toBeVisible();

    await page.locator('#btnToggleWsConfig').click();
    await expect(page.locator('#repConfigPanel')).toBeVisible();
    await page.locator('#repStatePreset').selectOption('CA');
    await expect(page.locator('#repAgencyShort')).toHaveValue('CA EDD');

    await page.locator('#btnSaveWsConfig').click();
    await expect(page.locator('#repPageTitle')).toContainText('CA EDD');
    const titleText = await page.locator('#repPageTitle').textContent();
    expect(titleText || '').not.toContain('Work Search Work Search');
    expect(pageErrors).toEqual([]);
  });

  test('5. Guide view runs release quality gates live and renders pass badges', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));

    await page.goto('/');
    await page.locator('#nav-help').click();
    await expect(page.locator('#qaGatesPanel')).toBeVisible();

    await page.locator('#btnRunQualityGates').click();
    await expect(page.locator('#qaGatesOverallBadge')).toHaveText('ALL GATES PASSED', { timeout: 25000 });
    await expect(page.locator('#qaGatesGrid')).toContainText('Static & Syntax Checks');
    await expect(page.locator('#qaGatesGrid')).toContainText('Security Boundaries & Unit Tests');
    await expect(page.locator('#qaGatesGrid')).toContainText('AI Guardrail & Anti-Hallucination Evals');
    await expect(page.locator('#qaGatesGrid')).toContainText('Secret & Hygiene Static Scan');
    expect(pageErrors).toEqual([]);
  });

  test('6. Live HTTP server enforces /files/ allowlist, CSRF origin check, and security headers', async ({ request }) => {
    const homeResp = await request.get('/');
    expect(homeResp.status()).toBe(200);
    expect(homeResp.headers()['x-content-type-options']).toBe('nosniff');
    expect(homeResp.headers()['x-frame-options']).toBe('DENY');

    const profileLeak = await request.get('/files/master/profile.json');
    expect(profileLeak.status()).toBe(404);

    const traversal = await request.get('/files/../../dashboard/server.py');
    expect(traversal.status()).toBe(404);

    const csrfPost = await request.post('/api/app/create', {
      headers: {
        Origin: 'https://evil.example',
        'Content-Type': 'application/json',
      },
      data: { company: 'Evil', role: 'Tester' },
    });
    expect(csrfPost.status()).toBe(403);
  });

  test('7. Negative E2E: rejects invalid payloads, disallowed uploads, traversal paths, and unknown routes', async ({ request }) => {
    // 1. Missing required fields on /api/app/create -> 400 with ok=false
    const emptyCreate = await request.post('/api/app/create', {
      data: { company: '', role: '' },
    });
    expect(emptyCreate.status()).toBe(400);
    const emptyJson = await emptyCreate.json();
    expect(emptyJson.ok).toBe(false);

    // 2. Malformed raw JSON body -> 400
    const badJsonResp = await request.post('/api/app/create', {
      headers: { 'Content-Type': 'application/json' },
      data: '{"company": "Broken"',
    });
    expect(badJsonResp.status()).toBe(400);

    // 3. Disallowed executable upload on /api/setup/parse-resume -> 400 with ok=false
    const badUpload = await request.post('/api/setup/parse-resume', {
      data: {
        filename: 'malware.exe',
        content_base64: Buffer.from('MZ_FAKE_BINARY').toString('base64'),
        use_ai: false,
      },
    });
    expect(badUpload.status()).toBe(400);
    const badUploadJson = await badUpload.json();
    expect(badUploadJson.ok).toBe(false);

    // 4. Tracker traversal and unknown API routes -> 404
    const trackerLeak = await request.get('/files/../../tracker/applications.json');
    expect(trackerLeak.status()).toBe(404);

    const unknownRoute = await request.post('/api/nonexistent/route', {
      data: { ping: true },
    });
    expect(unknownRoute.status()).toBe(404);
  });
});
