<script lang="ts">
	/**
	 * OpenWebVibes settings: stats and appearance only.
	 *
	 * WHAT THIS TAB IS NOW, AND WHY. It used to carry the whole harness control surface: context
	 * window math, trim targets, rollover thresholds, shedding ratios, steering injection, tool
	 * result caps, retry policy, batch chat operations, RAG retrieval tuning. Every one of those
	 * tuned something that REWRITES THE CHAT between the user and the model, and between them they
	 * are what produced the cache-breaking prefix rewrites and the injected turns this fork spent
	 * a week chasing. The standing rule now is that no harness control may reach into a chat.
	 *
	 * So the controls are gone from the UI. This is a UI removal, not a behaviour change: the
	 * stored values are untouched and the code paths read exactly what they read before. What the
	 * tab shows now is only the things that observe or decorate a turn:
	 *
	 *   Stats      what the engine and the row are allowed to report, and where they read from.
	 *   Appearance UI plugin slots, the info icon, the launcher status chip, thinking display.
	 *   Runtime    a read-only report of the launcher handshake. It controls nothing.
	 *   Tools      which builtin tools are on. Tools are the model's own actions, not a rewrite.
	 *
	 * Anything that used to sit here and shape the prompt is deliberately not re-added. If a
	 * control is ever wanted back, it belongs behind an explicit opt-in, not as a default row.
	 */
	import { getContext, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { createEventDispatcher } from 'svelte';
	import { toast } from 'svelte-sonner';

	import { settings } from '$lib/stores';
	import Switch from '$lib/components/common/Switch.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import UserSettingRow from './UserSettingRow.svelte';
	import UserSettingSection from './UserSettingSection.svelte';
	import { getExStatus, getExUi, type ExStatusResponse } from '$lib/apis/ex';
	import { resolveExSettings } from '$lib/utils/exSettings';
	import { exSlots, refreshSlots } from '$lib/stores/exSlots';
	import BuiltinsSection from './BuiltinsSection.svelte';

	const i18n: Writable<i18nType> = getContext('i18n');
	const dispatch = createEventDispatcher();

	const { saveSettings }: { saveSettings: (updated: Record<string, any>) => void | Promise<void> } = $props();

	let ex = $state(resolveExSettings($settings));
	let status: ExStatusResponse | null = $state(null);
	let uiReport: Record<string, any> | null = $state(null);
	let loading = $state(true);

	// Params the launcher fixed at startup. Reported, never overridden: the launcher is what
	// started the engine, so a value typed here would be a claim the process does not honour.
	const uiParams = (key: string) => {
		const value = ($settings?.params as Record<string, any>)?.[key];
		return value === null || value === undefined ? '' : String(value);
	};

	const refresh = async () => {
		loading = true;
		const res = await getExStatus(localStorage.token);
		if ('error' in res) {
			toast.error(`${res.error}`);
		} else {
			status = res;
			ex = resolveExSettings($settings);
		}
		loading = false;
	};

	const saveEx = async (patch: Record<string, any>) => {
		try {
			await saveSettings({ ex: { ...resolveExSettings($settings), ...patch } });
			dispatch('save');
		} catch {
			// The modal reports the save error; do not claim success here.
		}
		await refresh();
	};

	const refreshUi = async () => {
		const res = await getExUi(localStorage.token);
		uiReport = 'error' in res ? null : res;
		if (uiReport) exSlots.set(uiReport.resolved.slots);
	};

	onMount(() => {
		// Only what this tab still renders. The previous version refreshed nine endpoints, most of
		// them for sections that had already been removed, and a throw in any one of them left the
		// loading gate closed so the tab showed a spinner forever and nothing could be saved.
		refresh();
		refreshUi();
		refreshSlots(localStorage.token);
	});
</script>

<!-- Scrolling this tab needs three things, and the previous attempt only had the first.

     1. A bounded height. The wrapper above is overflow-hidden, so without a resolved height
        overflow-y-auto degrades to overflow-visible and the content is clipped with no bar.
        The parent chain now resolves: modal panel (fixed height, flex col) -> content pane
        (min-h-0 flex-1) -> ExSlotHost (h-full min-h-0 flex-col) -> this div.

     2. min-h-0 on each flex item in that chain, because a flex item defaults to
        min-height:auto and refuses to shrink below its content.

     3. The tab must NOT lay its own content out as a flex column. This was the actual bug:
        `flex flex-col` on this container makes every child a flex item, and flex items shrink
        by default (flex-shrink: 1). So each section compressed to fit the box instead of
        overflowing it, the container's scrollHeight never exceeded its clientHeight, and
        there was nothing to scroll even though the last rows were unreadable and unreachable.
        Block layout lets the children keep their natural height and overflow properly.

     A plain block that scrolls is the fix, not more classes on a flex column. -->
<div id="tab-openwebvibes" class="block h-full min-h-0 overflow-y-auto owv-scroll text-sm">
	<h2 class="text-sm font-medium text-gray-900 dark:text-white">
		{$i18n.t('settings.personal.vibes.title')}
	</h2>
	<p class="mb-3 text-[0.6875rem] text-gray-500 dark:text-gray-400">
		{$i18n.t('settings.personal.vibes.forkExistsBecause.description')}
	</p>

	{#if loading}
		<div class="flex items-center gap-2 text-xs text-gray-500">
			<Spinner />
			{$i18n.t('Loading')}
		</div>
	{:else}
		<UserSettingSection title="Engine status" first>
			<p class="mb-2 text-[0.6875rem] text-gray-500 dark:text-gray-400">
				What the stats row and the phase chip are allowed to report, and which file they read.
				These observe the engine; none of them changes what is sent.
			</p>

			<UserSettingRow
				let:labelId
				label={$i18n.t('settings.personal.vibes.liveStats.label')}
				description={$i18n.t('settings.personal.vibes.liveStats.description')}
			>
				<Switch
					state={ex.liveStats}
					ariaLabelledbyId={labelId}
					on:change={(e) => {
						saveEx({ liveStats: e.detail });
					}}
				/>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label="Engine chips"
				description="The engine, ctx and eta chips on the stats row and the phase chip. Off hides them; nothing stops running underneath."
			>
				<Switch
					state={ex.engineStatus}
					ariaLabelledbyId={labelId}
					on:change={(e) => {
						saveEx({ engineStatus: e.detail });
					}}
				/>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label="tok/s chip"
				description="The tok/s figure beside the engine phase chip above the composer. It shows whichever counter the token source below picks. Off hides the chip entirely; the counter keeps running."
			>
				<Switch
					state={ex.showTokRate !== false}
					ariaLabelledbyId={labelId}
					on:change={(e) => {
						saveEx({ showTokRate: e.detail });
					}}
				/>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label="Context ring"
				description="The filling ring beside the terminal icon. Click it for the full used/total figures and the rest of the status panel. Off hides the ring; the figure is still computed."
			>
				<Switch
					state={ex.showContextRing !== false}
					ariaLabelledbyId={labelId}
					on:change={(e) => {
						saveEx({ showContextRing: e.detail });
					}}
				/>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label="Context short figure"
				description="The small '68k/1M' text beside the ring. Off leaves just the ring, so nothing numeric is drawn in the composer at all."
			>
				<Switch
					state={ex.showContextShort !== false}
					ariaLabelledbyId={labelId}
					on:change={(e) => {
						saveEx({ showContextShort: e.detail });
					}}
				/>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label="Prefill eta"
				description="Seconds of prompt left to read, during prefill only. There is no eta while the model is thinking or answering: the generation budget is a cap, not an expected length."
			>
				<Switch
					state={ex.engineStatusEta}
					ariaLabelledbyId={labelId}
					on:change={(e) => {
						saveEx({ engineStatusEta: e.detail });
					}}
				/>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label={$i18n.t('settings.personal.vibes.tokenSource.label')}
				description={$i18n.t('settings.personal.vibes.tokenSource.description')}
			>
				<div class="flex gap-1">
					{#each ['engine', 'live'] as option}
						<button
							class="rounded-lg px-2 py-1 text-xs cursor-pointer {ex.statsTokenSource === option
								? 'bg-gray-100 text-gray-900 dark:bg-gray-800 dark:text-gray-100'
								: 'text-gray-600 dark:text-gray-400 hover:bg-gray-50/40 dark:hover:bg-gray-800/40'}"
							on:click={() => saveEx({ statsTokenSource: option })}
						title={option === 'live'
							? 'Live arrival rate only: measured as chunks arrive, updates in milliseconds. This is the fast one.'
							: "The engine's own rate from its log, which updates about once a second and lags. This is the slow one."}
						>
							{option === 'live' ? 'live (fast)' : 'engine (slow)'}
						</button>
					{/each}
				</div>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label="Log tail"
				description="How many lines of the engine log are read per poll. The engine prints about one line a second while a turn runs."
			>
				<div class="flex items-center gap-2">
					<input
						type="number"
						min="50"
						step="50"
						id={`${labelId}-control`}
						value={ex.engineStatusLines}
						aria-label="Log tail lines"
						class="h-7 w-20 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-right text-xs text-gray-700 outline-hidden transition-colors focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:focus:border-blue-500"
						on:change={(e) => {
							saveEx({ engineStatusLines: parseInt(e.currentTarget.value, 10) || 400 });
						}}
					/>
				</div>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label="Stale after"
				description="Seconds of silence after which the log is reported as not current instead of being shown as a live phase. The 585 rule."
			>
				<div class="flex items-center gap-2">
					<input
						type="number"
						min="5"
						step="5"
						id={`${labelId}-control`}
						value={ex.engineStatusMaxAge}
						aria-label="Stale after seconds"
						class="h-7 w-20 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-right text-xs text-gray-700 outline-hidden transition-colors focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:focus:border-blue-500"
						on:change={(e) => {
							saveEx({ engineStatusMaxAge: parseInt(e.currentTarget.value, 10) || 30 });
						}}
					/>
					<span class="text-xs text-gray-500">s</span>
				</div>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label="Engine log path"
				description="Blank uses the log the launcher writes. Set it only to read a different instance's log."
			>
				<input
					type="text"
					id={`${labelId}-control`}
					value={ex.engineLogPath}
					placeholder="launcher default"
					aria-label="Engine log path"
					class="h-7 w-56 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-right text-xs text-gray-700 outline-hidden transition-colors focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:focus:border-blue-500"
					on:change={(e) => {
						saveEx({ engineLogPath: e.currentTarget.value.trim() });
					}}
				/>
			</UserSettingRow>
		</UserSettingSection>

		<UserSettingSection title="Generation stats">
			<p class="mb-2 text-[0.6875rem] text-gray-500 dark:text-gray-400">
				How a finished turn is summarised. Display only.
			</p>

			<UserSettingRow
				let:labelId
				label="Per-phase stats"
				description="Record prefill, thinking and answering separately instead of one blended figure for the turn."
			>
				<Switch
					state={ex.enginePhaseStats}
					ariaLabelledbyId={labelId}
					on:change={(e) => {
						saveEx({ enginePhaseStats: e.detail });
					}}
				/>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label="Token calibration"
				description="Calibrate the row's token estimate against the engine's own count so the two agree."
			>
				<Switch
					state={ex.engineCalibration}
					ariaLabelledbyId={labelId}
					on:change={(e) => {
						saveEx({ engineCalibration: e.detail });
					}}
				/>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label="Thinking display"
				description="How reasoning is shown while it arrives."
			>
				<select
					id={`${labelId}-control`}
					class="rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 py-1 text-xs text-gray-700 outline-hidden dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300"
					value={ex.thinkingDisplay}
					on:change={(e) => saveEx({ thinkingDisplay: e.currentTarget.value })}
				>
					<option value="collapsed">collapsed</option>
					<option value="expanded">expanded</option>
					<option value="hidden">hidden</option>
				</select>
			</UserSettingRow>
		</UserSettingSection>

		<UserSettingSection title="Memory">
			<p class="mb-2 text-[0.6875rem] text-gray-500 dark:text-gray-400">
				How much recalled memory reaches the prompt each turn. The block is always built
				and placed before the newest turn; this only sets how large it may be.
			</p>

			<UserSettingRow
				let:labelId
				label="Memory block size"
				description="Character budget for the memory block. 0 uses the server default (28000). Still capped by the engine's context window share, so a large value cannot outgrow a smaller machine."
			>
				<input
					id={`${labelId}-control`}
					type="number"
					min="0"
					step="1000"
					class="w-24 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 py-1 text-right text-xs tabular-nums text-gray-700 outline-hidden dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300"
					value={ex.memoryBlockChars ?? 0}
					on:change={(e) => {
						const value = parseInt(e.currentTarget.value, 10);
						saveEx({ memoryBlockChars: Number.isFinite(value) && value > 0 ? value : 0 });
					}}
				/>
			</UserSettingRow>
		</UserSettingSection>

		<UserSettingSection title="Appearance">
			<UserSettingRow
				let:labelId
				label="Borderless panels"
				description="Hide the hairline borders the app draws around cards, menus and inputs. Focus outlines stay so keyboard navigation is still visible."
			>
				<Switch
					state={ex.noBorders !== false}
					ariaLabelledbyId={labelId}
					on:change={(e) => {
						saveEx({ noBorders: e.detail });
					}}
				/>
			</UserSettingRow>
			<UserSettingRow
				let:labelId
				label="Hide chat title"
				description="Do not draw the chat title over the transcript, where it overlaps text while scrolling. The title stays in the sidebar and tab."
			>
				<Switch
					state={ex.hideChatTitle === true}
					ariaLabelledbyId={labelId}
					on:change={(e) => {
						saveEx({ hideChatTitle: e.detail });
					}}
				/>
			</UserSettingRow>
		</UserSettingSection>


		<UserSettingSection title={$i18n.t('settings.personal.vibes.sections.ui.title')}>
			<p class="mb-2 text-[0.6875rem] text-gray-500 dark:text-gray-400">
				{$i18n.t('settings.personal.vibes.ui.plugins.description')}
			</p>
			<p class="mb-2 text-[0.6875rem] text-amber-600 dark:text-amber-400">
				{$i18n.t('settings.personal.vibes.ui.host.description')}
			</p>
			<p class="mb-2 text-[0.6875rem] text-gray-500 dark:text-gray-400">
				{$i18n.t('settings.personal.vibes.ui.core.description')}
			</p>

			<UserSettingRow let:labelId label={$i18n.t('settings.personal.vibes.ui.plugins.label')}>
				<Switch
					state={ex.uiPlugins}
					ariaLabelledbyId={labelId}
					on:change={(e) => saveEx({ uiPlugins: e.detail })}
				/>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label="Info icon"
				description="Show the small info affordance on messages."
			>
				<Switch
					state={ex.showInfoIcon}
					ariaLabelledbyId={labelId}
					on:change={(e) => {
						saveEx({ showInfoIcon: e.detail });
					}}
				/>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label="Launcher status chip"
				description="Show the launcher and handshake chip. Read-only; it reports what the launcher started."
			>
				<Switch
					state={ex.launcherStatus}
					ariaLabelledbyId={labelId}
					on:change={(e) => {
						saveEx({ launcherStatus: e.detail });
					}}
				/>
			</UserSettingRow>

			{#if uiReport}
				<div class="mt-2 text-xs">
					<p class="text-gray-500 dark:text-gray-400">{$i18n.t('settings.personal.vibes.ui.slots.label')}</p>
					<ul class="flex flex-col gap-1 mt-1 font-mono">
						{#each (uiReport.resolved.slots ?? []) as slot (slot.slot)}
							<li class="text-gray-600 dark:text-gray-300">
								{slot.slot}: {slot.state}{slot.plugin
									? ` (${slot.plugin} -> ${slot.component})`
									: ''} fallback {slot.fallback}
							</li>
						{/each}
					</ul>
					{#if (uiReport.resolved.refused ?? []).length}
						<p class="mt-1 text-red-600 dark:text-red-400">
							refused: {(uiReport.resolved.refused ?? [])
								.map((refused: { plugin?: string; reason?: string }) => `${refused.plugin ?? 'unknown'}: ${refused.reason}`)
								.join('; ')}
						</p>
					{/if}
				</div>
			{/if}
		</UserSettingSection>

		<UserSettingSection title="Builtin tools">
			<BuiltinsSection />
		</UserSettingSection>

		<UserSettingSection title={$i18n.t('settings.personal.vibes.sections.runtime.title')}>
			<p class="mb-2 text-[0.6875rem] text-gray-500 dark:text-gray-400">
				Read-only. What the launcher started the engine with, and which of those values the UI
				was told not to override. Nothing in this section is a control.
			</p>
			<div class="text-xs">
				{#if status?.launcher?.present}
					<p class="mb-1 text-gray-700 dark:text-gray-300">
						{$i18n.t('settings.personal.vibes.runtime.handshakeFrom.label')}:
						<span class="font-medium">{status.launcher.backend ?? 'unknown'}</span>
						<span class="text-gray-500">/ {status.launcher.model ?? 'unknown model'}</span>
					</p>
					{#if status.launcher.stale}
						<p class="mb-1 text-amber-600 dark:text-amber-400">
							{$i18n.t('settings.personal.vibes.runtime.stale.description')}
						</p>
					{/if}
					{#if Object.keys(status.launcher.locked).length === 0}
						<p class="text-gray-500 dark:text-gray-400">
							{$i18n.t('settings.personal.vibes.runtime.nothingLocked.description')}
						</p>
					{:else}
						<ul class="flex flex-col gap-1">
							{#each Object.entries(status.launcher.locked) as [param, value] (param)}
								<li class="flex items-center justify-between gap-2 text-xs">
									<span class="text-gray-600 dark:text-gray-400">{param}</span>
									<span class="font-mono text-gray-900 dark:text-white">{String(value)}</span>
								</li>
							{/each}
						</ul>
					{/if}
				{:else}
					<p class="text-gray-500 dark:text-gray-400">
						{$i18n.t('settings.personal.vibes.runtime.noHandshake.description')}
					</p>
				{/if}
			</div>

			{#if status?.launcher?.present && Object.keys(status.launcher.locked).length > 0}
				{#each ['temperature', 'top_p', 'top_k', 'ctx_size'] as param (param)}
					{#if status.launcher.locked[param] !== undefined}
						<UserSettingRow
							label={param}
							description={`${$i18n.t('settings.personal.vibes.runtime.lockedByLauncher.description')} ${$i18n.t('settings.personal.vibes.runtime.uiValue.label')}: ${uiParams(param) || 'not set'}`}
						>
							<span class="font-mono text-xs text-gray-500 dark:text-gray-400">
								{String(status.launcher.locked[param])}
							</span>
						</UserSettingRow>
					{/if}
				{/each}
			{/if}
		</UserSettingSection>
	{/if}
</div>
