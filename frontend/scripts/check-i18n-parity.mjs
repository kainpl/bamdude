// Verifies parity across BamDude locale files (en / uk).
// Both locales are strict — BamDude ships en + uk only, and both must always
// agree. Drift of any kind (missing key, extra key, placeholder mismatch,
// plural-form mismatch) fails CI.
//
// Checks performed:
//   1. Leaf-key sets are identical between en and uk.
//   2. Each leaf's {{placeholder}} set is identical.
//   3. Plural suffixes (CLDR-aware for Ukrainian):
//      - Every en key ending in _one / _other / _plural must exist in uk.
//      - Ukrainian has four CLDR plural categories (one / few / many / other)
//        while English has two (one / other), so uk legitimately carries
//        _few and _many variants that en does not. Those are NOT flagged as
//        "extra keys": we require each _few / _many in uk to have a matching
//        _one counterpart in uk (so they're not orphan forms).
//      - uk must NOT introduce an _one / _other key that en does not have
//        (that would mean uk invented a new pluralisable key).
//   4. No hardcoded English UI text in .tsx files: JSX text, the props whose
//      text is shown (title, placeholder, aria-label, alt, label, our
//      data-hint and the text props of our modals) and showToast() messages
//      go through t(). Ported from upstream (#3638). Whether every key the
//      code asks for exists is checked by
//      src/__tests__/i18n/keysResolve.test.ts, in both locales.
// Malformed input (missing `export default`, parse errors, non-string leaves,
// unsupported property kinds) fails loudly instead of silently passing.
// Exits 1 with a diagnostic report on any failure, else exits 0.
//
// Adapted from upstream Bambuddy's multi-locale parity checker. The upstream
// script supported a strict/informational tier split for 8 locales in various
// stages of completion; BamDude has exactly two locales and both are always
// strict, so the tier logic is removed.

import fs from 'node:fs';
import path from 'node:path';
import url from 'node:url';

const scriptDir = path.dirname(url.fileURLToPath(import.meta.url));
const frontendDir = path.resolve(scriptDir, '..');
const localesDir = path.join(frontendDir, 'src/i18n/locales');
const tsPath = path.join(frontendDir, 'node_modules/typescript/lib/typescript.js');

const tsModule = await import(url.pathToFileURL(tsPath).href);
const ts = tsModule.default ?? tsModule;

function collectLeaves(node, prefix, leaves) {
  if (!ts.isObjectLiteralExpression(node)) return;
  for (const prop of node.properties) {
    if (!ts.isPropertyAssignment(prop)) {
      console.error(
        `Unsupported property kind ${ts.SyntaxKind[prop.kind]} at "${prefix}" ` +
          `(locale files must use plain \`key: value\` assignments — no spread, shorthand, methods, or accessors).`,
      );
      process.exit(1);
    }
    let name;
    if (ts.isIdentifier(prop.name)) name = prop.name.text;
    else if (ts.isStringLiteral(prop.name) || ts.isNoSubstitutionTemplateLiteral(prop.name)) name = prop.name.text;
    // A numeric key is an ordinary key — `0:` and `'0':` are the same property
    // at runtime, and both are reached by the same `t('a.b.0')` lookup. Groups
    // keyed by an id the printer reports (air-duct modes) are written unquoted,
    // so refusing to read them aborted the whole run on the FIRST such file and
    // checked nothing at all — a parity hole disguised as a strictness rule.
    else if (ts.isNumericLiteral(prop.name)) name = prop.name.text;
    else if (ts.isComputedPropertyName(prop.name)) {
      console.error(`ComputedPropertyName not allowed in locale file at path "${prefix}"`);
      process.exit(1);
    } else {
      console.error(`Unsupported property-name kind ${ts.SyntaxKind[prop.name.kind]} at "${prefix}"`);
      process.exit(1);
    }
    const p = prefix ? `${prefix}.${name}` : name;
    if (ts.isObjectLiteralExpression(prop.initializer)) {
      collectLeaves(prop.initializer, p, leaves);
    } else {
      const value = extractStringValue(prop.initializer, p);
      leaves.set(p, value);
    }
  }
}

function extractStringValue(node, keyPath) {
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) return node.text;
  if (ts.isTemplateExpression(node)) {
    let out = node.head.text;
    for (const span of node.templateSpans) {
      out += '${' + span.expression.getText() + '}';
      out += span.literal.text;
    }
    return out;
  }
  console.error(
    `Non-string leaf at "${keyPath}" (kind=${ts.SyntaxKind[node.kind]}): ${node.getText()}\n` +
      `Locale files must only contain string or template literals as leaf values.`,
  );
  process.exit(1);
}

function loadLocale(filePath) {
  const src = fs.readFileSync(filePath, 'utf8');
  const sf = ts.createSourceFile(filePath, src, ts.ScriptTarget.Latest, true);
  if (sf.parseDiagnostics && sf.parseDiagnostics.length > 0) {
    console.error(`${filePath}: ${sf.parseDiagnostics.length} parse error(s):`);
    for (const d of sf.parseDiagnostics.slice(0, 10)) {
      const msg = typeof d.messageText === 'string' ? d.messageText : d.messageText.messageText;
      const { line, character } = sf.getLineAndCharacterOfPosition(d.start ?? 0);
      console.error(`  ${line + 1}:${character + 1} ${msg}`);
    }
    process.exit(1);
  }
  const leaves = new Map();
  let foundExport = false;
  ts.forEachChild(sf, (n) => {
    if (ts.isExportAssignment(n)) {
      foundExport = true;
      collectLeaves(n.expression, '', leaves);
    }
  });
  if (!foundExport) {
    console.error(`${filePath}: no \`export default\` found — locale files must use \`export default { ... }\`.`);
    process.exit(1);
  }
  if (leaves.size === 0) {
    console.error(`${filePath}: \`export default\` resolved to zero leaves — file is empty or not a nested object.`);
    process.exit(1);
  }
  return leaves;
}

const placeholderRe = /\{\{[^{}]+\}\}/g;

// Pure comparison logic, exported so tests can verify each failure mode
// without going through file IO or the TypeScript parser.
// Input:  locales = { en: Map<leafKey, leafString>, uk: Map<leafKey, leafString> }
// Output: { failed, reports: Array<{ label, items }> }
export function compareLocales(locales) {
  if (!locales.en) throw new Error('compareLocales requires a locales.en entry');
  const reports = [];
  const add = (label, items) => {
    if (items.length) reports.push({ label, items });
  };

  const enKeys = new Set(locales.en.keys());

  // Suffixes that are locale-legitimate additions (Ukrainian CLDR categories
  // English doesn't carry). Keys ending in these suffixes in the other locale
  // are tolerated when their _one counterpart exists in the same locale.
  const LOCALE_PLURAL_EXTRAS = {
    uk: ['_few', '_many'],
  };

  // Check 1: key-set equality (plural-aware)
  for (const [code, map] of Object.entries(locales)) {
    if (code === 'en') continue;
    const keys = new Set(map.keys());
    const missing = [...enKeys].filter((k) => !keys.has(k)).sort();

    // Partition extras: CLDR-legitimate plural additions vs actually-extra keys.
    const extrasAllowed = LOCALE_PLURAL_EXTRAS[code] ?? [];
    const extra = [];
    const orphanPlurals = [];
    for (const k of [...keys].sort()) {
      if (enKeys.has(k)) continue;
      const suffix = extrasAllowed.find((s) => k.endsWith(s));
      if (!suffix) {
        extra.push(k);
        continue;
      }
      // Strip the suffix and check that the _one counterpart exists IN THE
      // SAME LOCALE — an orphan _few without a _one is almost certainly a
      // translation mistake, not a real plural form.
      const base = k.slice(0, -suffix.length);
      if (!map.has(`${base}_one`)) {
        orphanPlurals.push(`${k} (no matching ${base}_one in ${code})`);
      }
    }
    add(`${code}: missing keys vs en`, missing);
    add(`${code}: extra keys vs en`, extra);
    add(`${code}: orphan plural forms (no _one counterpart)`, orphanPlurals);
  }

  // Check 2: placeholder set equality per leaf
  for (const [code, map] of Object.entries(locales)) {
    if (code === 'en') continue;
    const mismatches = [];
    for (const [key, enValue] of locales.en) {
      const otherValue = map.get(key);
      if (otherValue === undefined) continue;
      const enPlaceholders = new Set(enValue.match(placeholderRe) ?? []);
      const otherPlaceholders = new Set(otherValue.match(placeholderRe) ?? []);
      const missingPh = [...enPlaceholders].filter((p) => !otherPlaceholders.has(p));
      const extraPh = [...otherPlaceholders].filter((p) => !enPlaceholders.has(p));
      if (missingPh.length || extraPh.length) {
        mismatches.push(
          `${key}: en=${[...enPlaceholders].join(',') || '∅'} vs ${code}=${[...otherPlaceholders].join(',') || '∅'}`,
        );
      }
    }
    add(`${code}: placeholder mismatch vs en`, mismatches);
  }

  // Check 3: plural suffix presence + reverse _one / _other guard
  for (const [code, map] of Object.entries(locales)) {
    if (code === 'en') continue;
    const pluralIssues = [];
    for (const key of enKeys) {
      if (key.endsWith('_plural') && !map.has(key)) pluralIssues.push(`missing _plural key: ${key}`);
      if (key.endsWith('_one') && !map.has(key)) pluralIssues.push(`missing _one key: ${key}`);
      if (key.endsWith('_other') && !map.has(key)) pluralIssues.push(`missing _other key: ${key}`);
    }
    for (const key of map.keys()) {
      if (key.endsWith('_one') && !enKeys.has(key)) {
        pluralIssues.push(`unexpected _one not present in en: ${key}`);
      }
      if (key.endsWith('_other') && !enKeys.has(key)) {
        pluralIssues.push(`unexpected _other not present in en: ${key}`);
      }
    }
    add(`${code}: plural key mismatch`, pluralIssues);
  }

  return { failed: reports.length > 0, reports };
}

// Check 4 (upstream #3638): no hardcoded English in the UI.
//
// Text that is the same in every language is not flagged: brand, product and
// technical names, strings without a word in them, and values that look
// technical (paths, URLs, hosts, identifiers, example values). Anything else
// that must stay verbatim goes into HARDCODED_ALLOWED by exact value — a short
// list on purpose: a word a person reads belongs in the locales.
function isTheSameInEveryLanguage(value) {
  if (!value) return true;
  if (/^[\s\W_]+$/.test(value)) return true; // pure punctuation/whitespace
  if (value.length <= 2) return true; // a single character or a 2-char abbreviation
  if (/^[A-Z][A-Z0-9_]+$/.test(value)) return true; // ALL_CAPS_TOKEN
  if (/^v?\d+(\.\d+)+/.test(value)) return true; // version-like
  if (/^#?[0-9a-fA-F]{6}$|^#[0-9a-fA-F]{3,8}$/.test(value)) return true; // hex colour
  if (/^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$/i.test(value)) return true; // e-mail
  if (/^https?:\/\//.test(value)) return true; // URL
  // Brand, product and technical names written the same in every language.
  if (
    /^(BamDude|Bambu|Bambu Lab|Bambu Cloud|Bambu Studio|Orca|OrcaSlicer|Orca Slicer|MakerWorld|Printables|Thingiverse|Manyfold|Spoolman|Obico|OctoEverywhere|Tailscale|Zigbee|Zigbee2MQTT|Home Assistant|Tasmota|Shelly|WLED|Niimbot|Telegram|MarkdownV2|Discord|ntfy|Pushover|Gotify|Webhook|GitHub|GitLab|Gitea|Forgejo|Python|Ethernet|Wi-Fi|WiFi|MQTT|FTP|FTPS|HTTPS?|JSON|YAML|RTSP|TLS|SSL|OIDC|SSO|LDAP|TOTP|2FA|MFA|API|AMS|AMS 2 Pro|AMS-HT|AMS Lite|CRC|SHA-?256|kWh|dBm|MB|GB|KB|RGBA?|HSL|UTC|ISO|UI|G-code|gcode|GCODE|3MF|STL|STEP|PETG|PLA|ABS|PA|TPU|PEI|PA-CF|PVA|HIPS|ASA|PC|cm³|°C|°F|Esc|X1 Carbon|H2D Pro|A1 Mini|Swagger UI)$/.test(
      value,
    )
  )
    return true;
  return false;
}

// Upstream's five, our hover hint (data-hint), and the text props of our own
// Modal and ConfirmModal.
const SHOWN_PROPS = new Set([
  'title',
  'placeholder',
  'aria-label',
  'alt',
  'label',
  'data-hint',
  'message',
  'confirmText',
  'cancelText',
  'ariaLabel',
]);
const HARDCODED_ALLOWED = new Set([
  // brand names in placeholders
  'Google',
  'Polymaker',
  // example values in placeholders: a payload, a colour list, filament subtypes, a token, OIDC scopes
  '{"state": "ON"}',
  '{"state": "OFF"}',
  'RRGGBB,RRGGBB,RRGGBBAA',
  'Basic',
  'Basic, Matte, Silk...',
  'eyJ...',
  'openid email profile',
  // ForecastPanel's lead-time formula
  'max(g:',
]);

function isTechnicalText(value) {
  // HTML entities and the punctuation around a unit ("GB)", "kWh ·") carry no words
  const v = value.replace(/&[a-z]+;/g, ' ').replace(/^[\s\W]+|[\s\W]+$/g, '');
  if (!/[A-Za-z]{2,}/.test(v)) return true; // numbers, symbols, single letters
  if (isTheSameInEveryLanguage(v)) return true;
  if (/[/_@={}#\\]|https?:|\w\.\w|\d\.\d|^[a-z0-9.-]+$|^-{1,2}[a-z]/.test(v)) return true;
  return false;
}

// Input:  sources = Array<{ file, text }> (only .tsx files are scanned)
// Output: sorted "file:line: kind "value"" strings
export function findHardcodedStrings(sources, allowed = HARDCODED_ALLOWED) {
  const found = [];
  for (const { file, text } of sources) {
    if (!file.endsWith('.tsx')) continue;
    const sf = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
    const report = (node, kind, raw) => {
      const value = raw.replace(/\s+/g, ' ').trim();
      if (!value || isTechnicalText(value) || allowed.has(value)) return;
      const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;
      found.push(`${file}:${line}: ${kind} "${value}"`);
    };
    const literal = (node) =>
      node && (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) ? node.text : null;
    const visit = (node) => {
      if (ts.isJsxText(node)) {
        report(node, 'text', node.text);
      } else if (ts.isJsxAttribute(node) && SHOWN_PROPS.has(node.name.getText(sf)) && node.initializer) {
        const init = node.initializer;
        const value = literal(init) ?? (ts.isJsxExpression(init) ? literal(init.expression) : null);
        if (value !== null) report(node, node.name.getText(sf), value);
      } else if (ts.isCallExpression(node) && node.expression.getText(sf) === 'showToast') {
        const arg = node.arguments[0];
        if (arg && ts.isTemplateExpression(arg)) {
          // `Failed: ${e}` -> "Failed: …" (the interpolations would read as technical)
          report(node, 'showToast', arg.head.text + arg.templateSpans.map((s) => `…${s.literal.text}`).join(''));
        } else if (literal(arg) !== null) report(node, 'showToast', literal(arg));
      }
      ts.forEachChild(node, visit);
    };
    visit(sf);
  }
  return found.sort();
}

// The app's own sources: tests and the locales are not interface text.
function collectSources(dir, out = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name !== '__tests__' && entry.name !== 'i18n') collectSources(p, out);
    } else if (/\.(ts|tsx)$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name)) {
      out.push({ file: path.relative(frontendDir, p).split(path.sep).join('/'), text: fs.readFileSync(p, 'utf8') });
    }
  }
  return out;
}

// BamDude ships en + uk only; both are strict. Any other file in locales/
// is a configuration error — fail loudly rather than silently ignoring it,
// so nobody accidentally adds a third locale without updating the policy.
const EXPECTED_LOCALES = ['en', 'uk'];

// Skip file IO / process.exit when imported as a library (e.g. from tests).
const isMainModule = import.meta.url === url.pathToFileURL(process.argv[1] ?? '').href;
if (isMainModule) {
  const discovered = fs
    .readdirSync(localesDir)
    .filter((f) => f.endsWith('.ts'))
    .map((f) => f.slice(0, -3))
    .sort();

  const missing = EXPECTED_LOCALES.filter((c) => !discovered.includes(c));
  const extra = discovered.filter((c) => !EXPECTED_LOCALES.includes(c));
  if (missing.length) {
    console.error(`Expected locale file(s) not found in ${localesDir}: ${missing.join(', ')}`);
    process.exit(1);
  }
  if (extra.length) {
    console.error(
      `Unexpected locale file(s) in ${localesDir}: ${extra.join(', ')}\n` +
        `BamDude ships en + uk only. Update EXPECTED_LOCALES in this script + i18n/index.ts + CLAUDE.md if adding a new locale.`,
    );
    process.exit(1);
  }

  const locales = Object.fromEntries(
    EXPECTED_LOCALES.map((c) => [c, loadLocale(path.join(localesDir, `${c}.ts`))]),
  );

  const MAX_REPORT = 20;
  const { reports } = compareLocales(locales);
  const sources = collectSources(path.join(frontendDir, 'src'));
  const scannedTsx = sources.filter((s) => s.file.endsWith('.tsx')).length;
  const hardcoded = findHardcodedStrings(sources);
  if (hardcoded.length) {
    reports.push({
      label: 'hardcoded UI text, use t() (or HARDCODED_ALLOWED if it is the same in every language)',
      items: hardcoded,
    });
  }

  if (reports.length) {
    console.error('\n=== i18n parity failures ===');
    for (const { label, items } of reports) {
      console.error(`\n[${label}] (${items.length})`);
      items.slice(0, MAX_REPORT).forEach((i) => console.error(`  ${i}`));
      if (items.length > MAX_REPORT) console.error(`  ... and ${items.length - MAX_REPORT} more`);
    }
  }

  console.log('\nLocale leaf counts:');
  for (const [code, map] of Object.entries(locales)) {
    const tier = code === 'en' ? 'ref' : 'strict';
    console.log(`  ${code.padEnd(4)} ${String(map.size).padEnd(6)} [${tier}]`);
  }
  // The proof the text check read anything: a walk that found no file would
  // pass with nothing checked.
  console.log(`\nInterface text: ${scannedTsx} .tsx files read, ${hardcoded.length} hardcoded.`);
  if (scannedTsx < 100) {
    console.error(`\n❌ Only ${scannedTsx} .tsx files found under src/ – the text check read almost nothing.`);
    process.exit(1);
  }

  if (reports.length > 0) {
    console.error(`\n❌ i18n parity check failed (en vs ${EXPECTED_LOCALES.filter((c) => c !== 'en').join(', ')}).`);
    process.exit(1);
  }
  console.log(`\n✓ Locales in parity (en / ${EXPECTED_LOCALES.filter((c) => c !== 'en').join(' / ')}).`);
}
