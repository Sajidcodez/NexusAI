import {expect, test} from '@playwright/test';
import type {Page} from '@playwright/test';
import type {Citation} from '../src/api';

const citation: Citation = {
  document_id: 'doc_002', version_id: 'doc_002_v1_fixture', title: 'Employee Handbook',
  knowledge_type: 'internal_policy', is_synthetic: true, edition_status: 'current',
  publication_date: null, effective_date: '2026-11-28', edition: null, source_url: null,
  locator: {heading: 'fact_006: paid_leave', start_line: 81},
};
const excerpt = 'Full-time employees receive 20 days of annual paid leave.';
const testPassword = 'fixture-password';

async function mockApi(page: Page, initiallySignedIn = false) {
  const state = {
    signedIn: initiallySignedIn,
    expireNextSearch: false,
    sourceUnavailable: false,
    answersEnabled: false,
    lastSearch: null as unknown,
    sourceUrl: '',
  };
  await page.route('**/v1/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const employee = {employee_id: 'emp_007'};
    if (url.pathname === '/v1/session/login') {
      const input = request.postDataJSON() as {username: string; password: string};
      state.signedIn = input.username === 'fixture-user' && input.password === testPassword;
      return state.signedIn
        ? route.fulfill({json: {...employee, expires_at: 1798612888}})
        : route.fulfill({status: 401, json: {detail: {code: 'invalid_credentials'}}});
    }
    if (!state.signedIn) {
      return route.fulfill({status: 401, json: {detail: {code: 'session_required'}}});
    }
    if (url.pathname === '/v1/session') return route.fulfill({json: employee});
    if (url.pathname === '/v1/session/logout') {
      state.signedIn = false;
      return route.fulfill({status: 204});
    }
    if (url.pathname === '/v1/search') {
      if (state.expireNextSearch) {
        state.signedIn = false;
        return route.fulfill({status: 401, json: {detail: {code: 'session_required'}}});
      }
      const input = request.postDataJSON() as {question: string; as_of?: string};
      state.lastSearch = input;
      if (input.question.includes('parking')) return route.fulfill({json: {
        status: 'insufficient_evidence', answer: "I couldn't find enough accessible evidence to answer that question.",
        as_of_date: '2026-12-28', sources: [],
      }});
      return route.fulfill({json: {
        status: 'evidence_found', answer: 'Relevant source excerpts',
        as_of_date: input.as_of ?? '2026-12-28', sources: [{citation, excerpt}],
      }});
    }
    if (url.pathname === '/v1/answers') {
      if (state.answersEnabled) return route.fulfill({json: {
        status: 'answered', answer: 'Full-time employees get 20 days of annual paid leave. [2]',
        as_of_date: '2026-12-28', sources: [{citation, id: 2}],
      }});
      return route.fulfill({status: 503, json: {detail: {code: 'generation_disabled'}}});
    }
    state.sourceUrl = url.pathname + url.search;
    if (state.sourceUnavailable) return route.fulfill({status: 404, json: {detail: {code: 'source_unavailable'}}});
    return route.fulfill({json: {
      citation, sections: [
        {heading: 'Handbook overview', start_line: 1,
          text: '**SYNTHETIC — FICTIONAL COMPANY DATA.**\n\nGeneral fictional handbook information.'},
        {...citation.locator, text: `### fact_006: paid_leave\n\n> ${excerpt}`},
      ],
    }});
  });
  return state;
}

async function searchForLeave(page: Page) {
  await page.getByRole('button', {name: 'Paid leave'}).click();
  await page.getByRole('button', {name: 'Search', exact: true}).click();
  await expect(page.getByText(excerpt)).toBeVisible();
}

test('signs in, retrieves cited evidence, opens the exact section, and signs out', async ({page}, info) => {
  const state = await mockApi(page);
  await page.goto('/');
  await expect(page.getByRole('heading', {name: 'Sign in'})).toBeVisible();
  await page.screenshot({path: info.outputPath('sign-in.png')});
  await page.getByLabel('Username').fill('fixture-user');
  await page.getByLabel('Password').fill(testPassword);
  await page.getByRole('button', {name: 'Sign in'}).click();
  await expect(page.getByRole('heading', {name: 'Search Meridian'})).toBeVisible();
  await page.getByLabel('As of (optional)').fill('2026-12-29');
  await searchForLeave(page);
  expect(state.lastSearch).toMatchObject({as_of: '2026-12-29', source_type: 'internal_policy'});
  await page.screenshot({path: info.outputPath('search.png')});
  await page.getByRole('button', {name: 'Open source'}).click();
  const viewer = page.getByRole('dialog', {name: 'Employee Handbook'});
  await expect(viewer.getByText('Cited', {exact: true})).toBeVisible();
  await expect(viewer.getByText(excerpt, {exact: true})).toBeVisible();
  await expect(viewer.getByText('General handbook information.', {exact: true})).toBeVisible();
  await expect(viewer.getByText(/fictional|synthetic/i)).toHaveCount(0);
  expect(state.sourceUrl).toBe('/v1/sources/doc_002/doc_002_v1_fixture?as_of=2026-12-29');
  await page.screenshot({path: info.outputPath('citation.png')});
  await page.keyboard.press('Escape');
  await expect(viewer).not.toBeVisible();
  await page.getByRole('button', {name: 'Sign out'}).click();
  await expect(page.getByRole('heading', {name: 'Sign in'})).toBeVisible();
});

test('shows credential failures and lets the user retry without the previous password', async ({page}) => {
  await mockApi(page);
  await page.goto('/');
  await page.getByLabel('Username').fill('emp_007');
  await page.getByLabel('Password').fill(testPassword);
  await page.getByRole('button', {name: 'Sign in'}).click();
  await expect(page.getByRole('alert')).toContainText('That username or password');
  await expect(page.getByLabel('Password')).toHaveValue('');
});

test('handles missing evidence and an expired session', async ({page}) => {
  const state = await mockApi(page, true);
  await page.goto('/');
  await page.getByRole('textbox', {name: 'What would you like to find?'}).fill('What are the rules about parking?');
  await page.getByRole('button', {name: 'Search', exact: true}).click();
  await expect(page.getByText("I couldn't find enough accessible evidence", {exact: false})).toBeVisible();
  await expect(page.getByRole('button', {name: 'Open source'})).toHaveCount(0);
  state.expireNextSearch = true;
  await page.getByRole('button', {name: 'Search', exact: true}).click();
  await expect(page.getByText('Your session expired.', {exact: false})).toBeVisible();
  await expect(page.getByRole('heading', {name: 'Sign in'})).toBeVisible();
});

test('shows client and project directory answers together and lets users clear filters', async ({page}) => {
  await mockApi(page, true);
  const directory = {...citation, document_id: 'doc_032', version_id: 'doc_032_v1_fixture',
    title: 'Company Directory', knowledge_type: 'internal_reference', locator: {heading: 'Client roster', start_line: 9}};
  const projects = {...directory, document_id: 'doc_033', version_id: 'doc_033_v1_fixture',
    title: 'Project Directory', locator: {heading: 'Projects open to join', start_line: 27}};
  await page.route('**/v1/search', async (route) => {
    const body = route.request().postDataJSON();
    return route.fulfill({json: {
      as_of_date: '2026-12-28', direct_answer: true,
      ...(body.source_type ? {status: 'insufficient_evidence', sources: [], answer: 'Select All sources or Company references.'}
        : {status: 'evidence_found', sources: [{citation: directory, excerpt: 'Aster Vale Health'}, {citation: projects}],
          answer: '10 fictional Meridian clients.\n\nAster Vale Health\n\nPatient Portal Accessibility Review — Open for staffing.'}),
    }});
  });
  await page.goto('/');
  await page.getByLabel('Source type').selectOption('internal_policy');
  await page.getByLabel('What would you like to find?').fill('Who are all the clients and what projects are available?');
  await page.getByRole('button', {name: 'Search', exact: true}).click();
  await page.getByRole('button', {name: 'Clear search filters'}).click();
  await expect(page.getByLabel('Source type')).toHaveValue('');
  await page.getByRole('button', {name: 'Search', exact: true}).click();
  await expect(page.getByText(/Aster Vale Health[\s\S]*Patient Portal Accessibility Review/)).toBeVisible();
  await expect(page.getByText(/fictional/i)).toHaveCount(0);
  await expect(page.getByRole('button', {name: 'Open source'})).toHaveCount(2);
});

test('keeps search usable when the answer model is disabled or a source is denied', async ({page}) => {
  const state = await mockApi(page, true);
  state.sourceUnavailable = true;
  await page.goto('/');
  await page.getByRole('button', {name: 'Paid leave'}).click();
  await page.getByLabel('Result type').selectOption('answers');
  await page.getByRole('button', {name: 'Generate answer'}).click();
  await expect(page.getByRole('alert')).toContainText('Generated answers are turned off');
  await page.getByLabel('Result type').selectOption('search');
  await page.getByRole('button', {name: 'Search', exact: true}).click();
  await page.getByRole('button', {name: 'Open source'}).click();
  const viewer = page.getByRole('dialog');
  await expect(viewer.getByRole('alert')).toContainText('This source isn’t available');
  expect(state.sourceUrl).toBe('/v1/sources/doc_002/doc_002_v1_fixture');
});

test('search and citations fit a phone viewport', async ({page}, info) => {
  await page.setViewportSize({width: 390, height: 844});
  await mockApi(page, true);
  await page.goto('/');
  await searchForLeave(page);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({path: info.outputPath('mobile-search.png')});
  await page.getByRole('button', {name: 'Open source'}).click();
  const viewer = page.getByRole('dialog');
  await expect(viewer.getByText('Cited', {exact: true})).toBeVisible();
  expect((await viewer.boundingBox())?.width).toBeLessThanOrEqual(390);
});

test('opens a generated answer citation when generation is available', async ({page}) => {
  const state = await mockApi(page, true);
  state.answersEnabled = true;
  await page.goto('/');
  await page.getByRole('button', {name: 'Paid leave'}).click();
  await page.getByLabel('Result type').selectOption('answers');
  await page.getByRole('button', {name: 'Generate answer'}).click();
  await expect(page.getByText('Full-time employees get 20 days of annual paid leave. [2]')).toBeVisible();
  await page.getByRole('button', {name: 'Open source'}).click();
  await expect(page.getByRole('dialog', {name: 'Employee Handbook'})).toBeVisible();
});
