<script lang="ts">
	import { addFuel, devices, explain, fuelLog, InvalidInput, ruleSettings, saveRules } from '#lib/api.ts';
	import { num, tripDate } from '#lib/format.ts';
	import { validateFuel, validateRules, type FieldErrors } from '#lib/forms.ts';
	import type { Device, FuelLog, RuleSettings } from '#lib/types.ts';
	import { ACCENTS } from '#lib/theme.ts';
	import { setAccent, theme } from '#lib/theme.svelte.ts';

	// the form fields of the UI mockup; the api also accepts the critical limits
	const RULE_FIELDS = [
		{ id: 'rCoolant', field: 'coolant_max.warn_c' },
		{ id: 'rTrim', field: 'fuel_trim.warn_pct' },
		{ id: 'rVmin', field: 'charging.min_v' },
		{ id: 'rVmax', field: 'charging.max_v' }
	];

	let settings = $state<RuleSettings | null>(null);
	let fuel = $state<FuelLog | null>(null);
	let devs = $state<Device[]>([]);
	let loadError = $state<string | null>(null);

	let ruleInputs = $state<Record<string, string>>({});
	let ruleErrors = $state<FieldErrors>({});
	let ruleMsg = $state('');
	let litres = $state('');
	let km = $state('');
	let fuelErrors = $state<FieldErrors>({});
	let fuelMsg = $state('');
	let toast = $state('');
	let toastTimer: ReturnType<typeof setTimeout> | undefined;

	function show(text: string) {
		toast = text;
		clearTimeout(toastTimer);
		toastTimer = setTimeout(() => (toast = ''), 2200);
	}

	function fill(s: RuleSettings) {
		settings = s;
		ruleInputs = Object.fromEntries(
			RULE_FIELDS.map(({ field }) => {
				const [r, p] = field.split('.');
				return [field, String(s.rules[r]?.[p] ?? '')];
			})
		);
	}

	$effect(() => {
		Promise.all([ruleSettings(), fuelLog(), devices()])
			.then(([s, f, d]) => {
				fill(s);
				fuel = f;
				devs = d;
			})
			.catch((e) => (loadError = explain(e)));
	});

	const label = (field: string) => {
		const [r, p] = field.split('.');
		const l = settings?.limits[r]?.[p];
		return l ? `${l.label} (${l.unit === '%' ? '±%' : l.unit})` : field;
	};
	const firstError = (e: FieldErrors) => Object.values(e)[0] ?? '';

	async function submitRules(ev: SubmitEvent) {
		ev.preventDefault();
		if (!settings) return;
		const { values, errors } = validateRules(ruleInputs, settings.limits, settings.rules);
		ruleErrors = errors;
		ruleMsg = firstError(errors);
		if (ruleMsg) return;
		try {
			fill(await saveRules(values));
			show('Τα όρια αποθηκεύτηκαν');
		} catch (e) {
			if (e instanceof InvalidInput) {
				ruleErrors = e.fields;
				ruleMsg = firstError(e.fields) || 'Μη έγκυρες τιμές.';
			} else ruleMsg = explain(e);
		}
	}

	async function submitFuel(ev: SubmitEvent) {
		ev.preventDefault();
		const last = fuel?.entries[0]?.odometer_km ?? null;
		const v = validateFuel(litres, km, last);
		fuelErrors = v.errors;
		fuelMsg = firstError(v.errors);
		if (fuelMsg) return;
		try {
			fuel = await addFuel(v.litres, v.odometer_km);
			litres = km = '';
			show('Το γέμισμα καταχωρήθηκε');
		} catch (e) {
			if (e instanceof InvalidInput) {
				fuelErrors = e.fields;
				fuelMsg = firstError(e.fields) || 'Μη έγκυρες τιμές.';
			} else fuelMsg = explain(e);
		}
	}

	function clearRule(field: string) {
		delete ruleErrors[field];
		ruleErrors = { ...ruleErrors };
		ruleMsg = '';
	}
	function clearFuel(field: string) {
		delete fuelErrors[field];
		fuelErrors = { ...fuelErrors };
		fuelMsg = '';
	}

	let accentBusy = $state(false);
	let accentMsg = $state('');
	async function pickAccent(id: string, name: string) {
		accentBusy = true;
		accentMsg = '';
		try {
			await setAccent(id);
			show(`Χρώμα: ${name}`);
		} catch (e) {
			accentMsg = e instanceof InvalidInput ? firstError(e.fields) || 'Μη έγκυρη τιμή.' : explain(e);
		} finally {
			accentBusy = false;
		}
	}

	const ingestUrl = $derived(typeof location === 'undefined' ? '' : `http://${location.hostname}:8081/ingest`);
</script>

<section class="view" aria-label="Ρυθμίσεις">
	{#if loadError}
		<div class="card empty" role="alert">{loadError}</div>
	{:else if !settings}
		<div class="empty">Φόρτωση…</div>
	{:else}
		<h2>Όρια ειδοποιήσεων</h2>
		<form class="card" id="rulesForm" novalidate onsubmit={submitRules}>
			{#each [RULE_FIELDS.slice(0, 2), RULE_FIELDS.slice(2)] as row, i (i)}
				<div class="f-row">
					{#each row as f (f.id)}
						<div>
							<label class="f" for={f.id}>{label(f.field)}</label>
							<input
								id={f.id}
								inputmode="decimal"
								class:bad={!!ruleErrors[f.field]}
								aria-invalid={!!ruleErrors[f.field]}
								bind:value={ruleInputs[f.field]}
								oninput={() => clearRule(f.field)}
							/>
						</div>
					{/each}
				</div>
			{/each}
			<div class="err" id="rulesErr" role="alert">{ruleMsg}</div>
			<button class="btn" type="submit">Αποθήκευση ορίων</button>
		</form>

		<h2>Γέμισμα καυσίμου</h2>
		<form class="card" id="fuelForm" novalidate onsubmit={submitFuel}>
			<div class="f-row">
				<div>
					<label class="f" for="fLit">Λίτρα</label>
					<input id="fLit" inputmode="decimal" placeholder="π.χ. 38.5" class:bad={!!fuelErrors.litres}
						aria-invalid={!!fuelErrors.litres} bind:value={litres} oninput={() => clearFuel('litres')} />
				</div>
				<div>
					<label class="f" for="fKm">Χιλιόμετρα (οδόμετρο)</label>
					<input id="fKm" inputmode="numeric" placeholder="π.χ. 214830" class:bad={!!fuelErrors.odometer_km}
						aria-invalid={!!fuelErrors.odometer_km} bind:value={km} oninput={() => clearFuel('odometer_km')} />
				</div>
			</div>
			<div class="err" id="fuelErr" role="alert">{fuelMsg}</div>
			<button class="btn ghost" type="submit">Καταχώρηση</button>
			<div class="hint">
				Γέμιζε μέχρι επάνω: από δύο διαδοχικά γεμίσματα βαθμονομείται η εκτίμηση κατανάλωσης.
				{#if fuel && fuel.calibration.pairs > 0}
					Συντελεστής {num(fuel.calibration.factor, 2)} (VE {num(fuel.calibration.ve, 2)}), από
					{fuel.calibration.pairs} {fuel.calibration.pairs === 1 ? 'διάστημα' : 'διαστήματα'}.
				{/if}
			</div>
			{#if fuel && fuel.entries.length}
				<div data-testid="fuel-entries" style="margin-top:8px">
					{#each fuel.entries.slice(0, 5) as e (e.id)}
						<div class="check">
							<div style="flex:1"><div class="d">{tripDate(e.ts)}</div></div>
							<div class="v">{num(e.litres, 1)} l · {num(e.odometer_km)} km</div>
						</div>
					{/each}
				</div>
			{/if}
		</form>

		<h2>Συσκευή</h2>
		<div class="card" data-testid="devices">
			{#each devs as d (d.name)}
				<div class="check">
					<div style="flex:1">
						<div class="n">{d.name}</div>
						<div class="d">
							Λογισμικό {d.sw ?? '–'} · {d.last_seen_at ? `τελευταία επαφή ${tripDate(d.last_seen_at)}` : 'δεν έχει στείλει ακόμα'}
						</div>
					</div>
					<span class="badge {d.last_seen_at && Date.now() - d.last_seen_at < 120_000 ? 'b-ok' : 'b-muted'}">
						{d.last_seen_at && Date.now() - d.last_seen_at < 120_000 ? 'συνδεδεμένη' : 'εκτός'}
					</span>
				</div>
			{:else}
				<div class="empty">Καμία συσκευή. Δες το QUICKSTART (server/scripts/create-device.sh).</div>
			{/each}
			<div class="check">
				<div style="flex:1">
					<div class="n">Ingest endpoint</div>
					<div class="d" style="font-family:var(--mono)">{ingestUrl}</div>
				</div>
			</div>
		</div>
	{/if}

	<h2>Εμφάνιση</h2>
	<div class="card" data-testid="appearance">
		<div class="f" id="accentLabel">Χρώμα εφαρμογής</div>
		<div class="swatches" role="radiogroup" aria-labelledby="accentLabel">
			{#each ACCENTS as a (a.id)}
				<button
					type="button"
					class="swatch"
					role="radio"
					aria-checked={theme.id === a.id}
					aria-label={a.label}
					title={a.label}
					data-testid="accent-{a.id}"
					style="--c:{a.color}"
					disabled={accentBusy}
					onclick={() => pickAccent(a.id, a.label)}
				></button>
			{/each}
		</div>
		<div class="err" id="accentErr" role="alert">{accentMsg}</div>
		<div class="hint">Αποθηκεύεται στον server: ίδιο χρώμα σε κινητό και laptop.</div>
	</div>
	<div class="toast" class:show={!!toast} role="status">{toast}</div>
</section>
