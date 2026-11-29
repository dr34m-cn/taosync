<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { Aim, Clock, Delete, Edit, RefreshRight, ZoomIn, ZoomOut } from '@element-plus/icons-vue';
import {
  buildJobLinkGraph,
  estimatePillWidth,
  getConnectedSubgraph,
  truncateDisplayText,
} from '@/utils/jobLinkGraph';

const props = defineProps({
  rules: { type: Array, default: () => [] },
  jobs: { type: Array, default: () => [] },
});
const emit = defineEmits(['view-logs', 'edit-rule', 'remove-rule']);

const { t } = useI18n();
const viewportRef = ref(null);
const scale = ref(1);
const hoveredNodeId = ref(null);
const selectedNodeId = ref(null);
const selectedEdgeId = ref(null);
const dragging = ref(false);
let dragState = null;

const graph = computed(() => buildJobLinkGraph(props.rules, props.jobs));
const nodeById = computed(() => new Map(graph.value.nodes.map(node => [node.id, node])));
const edgeById = computed(() => new Map(graph.value.edges.map(edge => [edge.id, edge])));
const ruleById = computed(() => new Map(props.rules.map(rule => [rule.id, rule])));
const jobRemarkMap = computed(() => new Map(props.jobs.map(job => [job.id, job.remark || ''])));

const jobFullLabel = id => [jobRemarkMap.value.get(id), `#${id}`].filter(Boolean).join(' ');

const edgeBadgeText = edge => {
  if (edge.rules.length > 1) {
    return t('jobLinks.ruleCountBadge', { count: edge.rules.length });
  }
  const rule = edge.primaryRule;
  const cond = rule.condition === 'success' ? t('jobLinks.shortSuccess') : t('jobLinks.shortFinished');
  const timing = rule.minutes > 0
    ? t('jobLinks.shortMinutes', { minutes: rule.minutes })
    : t('jobLinks.shortImmediate');
  return `${cond} · ${timing}`;
};

const decoratedEdges = computed(() => graph.value.edges.map(edge => {
  const badge = edgeBadgeText(edge);
  return {
    ...edge,
    badge,
    pillWidth: estimatePillWidth(badge),
  };
}));

const activeNodeId = computed(() => hoveredNodeId.value ?? selectedNodeId.value);

const highlight = computed(() => {
  if (selectedEdgeId.value && hoveredNodeId.value == null) {
    const edge = edgeById.value.get(selectedEdgeId.value);
    if (edge) {
      return {
        active: true,
        nodeIds: new Set([edge.source, edge.target]),
        edgeIds: new Set([edge.id]),
      };
    }
  }
  if (activeNodeId.value != null) {
    const sub = getConnectedSubgraph(graph.value, activeNodeId.value);
    return { active: true, ...sub };
  }
  return { active: false, nodeIds: new Set(), edgeIds: new Set() };
});

const selectedNode = computed(() => (selectedNodeId.value != null ? nodeById.value.get(selectedNodeId.value) || null : null));
const selectedEdge = computed(() => (selectedEdgeId.value != null ? edgeById.value.get(selectedEdgeId.value) || null : null));

const selectedNodeUpstream = computed(() => {
  if (!selectedNode.value) return [];
  return props.rules.filter(rule => Array.isArray(rule.targets) && rule.targets.includes(selectedNode.value.id));
});

const selectedNodeDownstream = computed(() => {
  if (!selectedNode.value) return [];
  return props.rules.filter(rule => rule.source === selectedNode.value.id);
});

const conditionText = value => (value === 'success' ? t('jobLinks.success') : t('jobLinks.finished'));
const timingText = minutes => (minutes ? t('jobLinks.afterMinutes', { minutes }) : t('jobLinks.immediate'));
const roleLabel = role => ({
  root: t('jobLinks.roleRoot'),
  relay: t('jobLinks.roleRelay'),
  leaf: t('jobLinks.roleLeaf'),
}[role] || '');

const markerForEdge = edge => {
  if (edge.tone === 'success') return 'url(#job-link-arrow-success)';
  if (edge.tone === 'mixed') return 'url(#job-link-arrow-mixed)';
  return 'url(#job-link-arrow-finished)';
};

function clampScale(next) {
  return Math.round(Math.max(0.5, Math.min(1.8, next)) * 100) / 100;
}

function zoomIn() {
  scale.value = clampScale(scale.value + 0.15);
}

function zoomOut() {
  scale.value = clampScale(scale.value - 0.15);
}

function resetZoom() {
  scale.value = 1;
}

function fitToView() {
  const el = viewportRef.value;
  if (!el || !graph.value.width || !graph.value.height) {
    scale.value = 1;
    return;
  }
  const availW = Math.max(240, el.clientWidth - 20);
  const availH = Math.max(220, el.clientHeight - 20);
  const fit = Math.min(1, availW / graph.value.width, availH / graph.value.height);
  scale.value = clampScale(Math.max(0.6, fit));
}

function selectNode(id) {
  selectedEdgeId.value = null;
  selectedNodeId.value = selectedNodeId.value === id ? null : id;
}

function selectEdge(id) {
  selectedNodeId.value = null;
  selectedEdgeId.value = selectedEdgeId.value === id ? null : id;
}

function clearSelection() {
  selectedNodeId.value = null;
  selectedEdgeId.value = null;
}

function resolveFullRule(rule) {
  return ruleById.value.get(rule.id) || rule;
}

function openRuleLogs(rule) {
  emit('view-logs', resolveFullRule(rule));
}

function editRule(rule) {
  emit('edit-rule', resolveFullRule(rule));
}

function removeRule(rule) {
  emit('remove-rule', resolveFullRule(rule));
}

function onEdgeDblClick(edge) {
  if (edge.rules.length === 1) {
    editRule(edge.rules[0]);
  }
}

function onPointerDown(event) {
  if (event.button !== 0) return;
  if (event.target.closest('.graph-node, .graph-edge-group')) return;
  const el = viewportRef.value;
  if (!el) return;
  dragging.value = true;
  dragState = {
    x: event.clientX,
    y: event.clientY,
    left: el.scrollLeft,
    top: el.scrollTop,
    moved: false,
  };
}

function onPointerMove(event) {
  if (!dragState || !viewportRef.value) return;
  const dx = event.clientX - dragState.x;
  const dy = event.clientY - dragState.y;
  if (Math.abs(dx) > 3 || Math.abs(dy) > 3) {
    dragState.moved = true;
  }
  viewportRef.value.scrollLeft = dragState.left - dx;
  viewportRef.value.scrollTop = dragState.top - dy;
}

function onPointerUp() {
  if (dragState && !dragState.moved) {
    clearSelection();
  }
  dragging.value = false;
  dragState = null;
}

function onWheel(event) {
  if (!event.ctrlKey && !event.metaKey) return;
  event.preventDefault();
  scale.value = clampScale(scale.value + (event.deltaY < 0 ? 0.1 : -0.1));
}

watch(
  () => [props.rules, props.jobs],
  async () => {
    if (selectedNodeId.value != null && !nodeById.value.has(selectedNodeId.value)) {
      selectedNodeId.value = null;
    }
    if (selectedEdgeId.value != null && !edgeById.value.has(selectedEdgeId.value)) {
      selectedEdgeId.value = null;
    }
    await nextTick();
    fitToView();
  },
);

onMounted(async () => {
  await nextTick();
  fitToView();
});
</script>

<template>
  <div class="job-link-graph">
    <el-empty v-if="!graph.nodes.length" :description="t('jobLinks.empty')" :image-size="72" />
    <template v-else>
      <div class="graph-header">
        <div class="graph-meta">
          <span class="graph-summary">
            {{ t('jobLinks.overviewSummary', { nodes: graph.nodes.length, rules: graph.ruleCount }) }}
          </span>
          <div class="graph-legend" aria-hidden="true">
            <span class="legend-item">
              <span class="legend-line is-finished" />
              {{ t('jobLinks.finished') }}
            </span>
            <span class="legend-item">
              <span class="legend-line is-success" />
              {{ t('jobLinks.success') }}
            </span>
            <span class="legend-item">
              <span class="legend-line is-delayed" />
              {{ t('jobLinks.delayedLegend') }}
            </span>
          </div>
        </div>
        <div class="graph-controls">
          <el-button-group size="small">
            <el-tooltip :content="t('jobLinks.zoomOut')">
              <el-button :icon="ZoomOut" :aria-label="t('jobLinks.zoomOut')" :disabled="scale <= 0.5" @click="zoomOut" />
            </el-tooltip>
            <el-tooltip :content="t('jobLinks.zoomReset')">
              <el-button :aria-label="t('jobLinks.zoomReset')" @click="resetZoom">{{ Math.round(scale * 100) }}%</el-button>
            </el-tooltip>
            <el-tooltip :content="t('jobLinks.zoomIn')">
              <el-button :icon="ZoomIn" :aria-label="t('jobLinks.zoomIn')" :disabled="scale >= 1.8" @click="zoomIn" />
            </el-tooltip>
            <el-tooltip :content="t('jobLinks.zoomFit')">
              <el-button :icon="Aim" :aria-label="t('jobLinks.zoomFit')" @click="fitToView" />
            </el-tooltip>
          </el-button-group>
        </div>
      </div>

      <div
        ref="viewportRef"
        class="graph-viewport"
        :class="{ 'is-dragging': dragging }"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="onPointerUp"
        @pointerleave="onPointerUp"
        @wheel="onWheel"
      >
        <div
          class="graph-stage"
          :style="{ width: `${Math.ceil(graph.width * scale)}px`, height: `${Math.ceil(graph.height * scale)}px` }"
        >
          <svg
            class="graph-svg"
            :width="Math.ceil(graph.width * scale)"
            :height="Math.ceil(graph.height * scale)"
            :viewBox="`0 0 ${graph.width} ${graph.height}`"
            role="img"
            :aria-label="t('jobLinks.title')"
          >
            <defs>
              <marker id="job-link-arrow-finished" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" class="arrow-finished" />
              </marker>
              <marker id="job-link-arrow-success" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" class="arrow-success" />
              </marker>
              <marker id="job-link-arrow-mixed" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" class="arrow-mixed" />
              </marker>
            </defs>

            <g class="edges-layer">
              <g
                v-for="edge in decoratedEdges"
                :key="edge.id"
                class="graph-edge-group"
                :class="[
                  `tone-${edge.tone}`,
                  {
                    'is-delayed': edge.hasDelay,
                    'is-selected': selectedEdgeId === edge.id,
                    'is-highlighted': highlight.active && highlight.edgeIds.has(edge.id),
                    'is-dimmed': highlight.active && !highlight.edgeIds.has(edge.id),
                  },
                ]"
                role="button"
                tabindex="0"
                :aria-label="`${jobFullLabel(edge.source)} -> ${jobFullLabel(edge.target)} (${edge.badge})`"
                @click.stop="selectEdge(edge.id)"
                @dblclick.stop="onEdgeDblClick(edge)"
                @keydown.enter.prevent="selectEdge(edge.id)"
                @keydown.space.prevent="selectEdge(edge.id)"
              >
                <path :d="edge.path" class="edge-hit" />
                <path :d="edge.path" class="edge-line" :marker-end="markerForEdge(edge)" />
                <g class="edge-badge" :transform="`translate(${edge.labelX}, ${edge.labelY})`">
                  <rect
                    :x="-edge.pillWidth / 2"
                    y="-11"
                    :width="edge.pillWidth"
                    height="22"
                    rx="11"
                    class="edge-badge-bg"
                  />
                  <text y="0.5" text-anchor="middle" dominant-baseline="central" class="edge-badge-text">
                    {{ edge.badge }}
                  </text>
                </g>
              </g>
            </g>

            <g class="nodes-layer">
              <g
                v-for="node in graph.nodes"
                :key="node.id"
                class="graph-node"
                :class="[
                  `role-${node.role}`,
                  {
                    'is-selected': selectedNodeId === node.id,
                    'is-highlighted': highlight.active && highlight.nodeIds.has(node.id),
                    'is-dimmed': highlight.active && !highlight.nodeIds.has(node.id),
                  },
                ]"
                :transform="`translate(${node.x}, ${node.y})`"
                role="button"
                tabindex="0"
                :aria-label="jobFullLabel(node.id)"
                @mouseenter="hoveredNodeId = node.id"
                @mouseleave="hoveredNodeId = null"
                @click.stop="selectNode(node.id)"
                @keydown.enter.prevent="selectNode(node.id)"
                @keydown.space.prevent="selectNode(node.id)"
              >
                <title>{{ jobFullLabel(node.id) }}</title>
                <rect :width="node.width" :height="node.height" rx="10" class="node-card" />
                <rect x="0" y="8" width="4" :height="node.height - 16" rx="2" class="node-accent" />
                <text x="14" y="23" class="node-id">#{{ node.id }}</text>
                <text :x="node.width - 12" y="23" text-anchor="end" class="node-role">{{ roleLabel(node.role) }}</text>
                <text x="14" y="46" class="node-name">
                  {{ truncateDisplayText(node.remark || `#${node.id}`, 20) }}
                </text>
              </g>
            </g>
          </svg>
        </div>
      </div>

      <div class="graph-detail" aria-live="polite">
        <template v-if="selectedNode">
          <div class="detail-head">
            <div class="detail-title">
              <strong>{{ jobFullLabel(selectedNode.id) }}</strong>
              <el-tag size="small" effect="plain">{{ roleLabel(selectedNode.role) }}</el-tag>
            </div>
            <el-button link size="small" :icon="RefreshRight" @click="clearSelection">{{ t('jobLinks.clearSelection') }}</el-button>
          </div>
          <div class="detail-columns">
            <div class="detail-col">
              <div class="detail-col-label">{{ t('jobLinks.upstream') }}</div>
              <div v-if="!selectedNodeUpstream.length" class="detail-empty">{{ t('jobLinks.noUpstream') }}</div>
              <div v-for="rule in selectedNodeUpstream" :key="`in-${rule.id}`" class="detail-rule">
                <div class="detail-rule-info">
                  <div class="detail-rule-main">
                    <strong>{{ jobFullLabel(rule.source) }}</strong>
                    <el-tag size="small" :type="rule.condition === 'success' ? 'success' : 'primary'" effect="plain">
                      {{ conditionText(rule.condition) }}
                    </el-tag>
                    <span class="detail-rule-meta">{{ timingText(rule.minutes) }}</span>
                  </div>
                  <div v-if="rule.targets.length > 1" class="detail-rule-targets">
                    <span class="detail-rule-meta">{{ t('jobLinks.ruleTargets') }}:</span>
                    <el-tag v-for="targetId in rule.targets" :key="targetId" size="small" type="info" effect="plain">
                      {{ jobFullLabel(targetId) }}
                    </el-tag>
                  </div>
                </div>
                <div class="detail-rule-actions">
                  <el-button link type="primary" size="small" :icon="Edit" @click="editRule(rule)">{{ t('common.edit') }}</el-button>
                  <el-button link type="primary" size="small" :icon="Clock" @click="openRuleLogs(rule)">{{ t('jobLinks.logs') }}</el-button>
                  <el-button link type="danger" size="small" :icon="Delete" @click="removeRule(rule)">{{ t('common.delete') }}</el-button>
                </div>
              </div>
            </div>
            <div class="detail-col">
              <div class="detail-col-label">{{ t('jobLinks.downstream') }}</div>
              <div v-if="!selectedNodeDownstream.length" class="detail-empty">{{ t('jobLinks.noDownstream') }}</div>
              <div v-for="rule in selectedNodeDownstream" :key="`out-${rule.id}`" class="detail-rule">
                <div class="detail-rule-info">
                  <div class="detail-rule-main">
                    <el-tag size="small" :type="rule.condition === 'success' ? 'success' : 'primary'" effect="plain">
                      {{ conditionText(rule.condition) }}
                    </el-tag>
                    <span class="detail-rule-meta">{{ timingText(rule.minutes) }}</span>
                  </div>
                  <div class="detail-rule-targets">
                    <el-tag v-for="targetId in rule.targets" :key="targetId" size="small" effect="plain">
                      {{ jobFullLabel(targetId) }}
                    </el-tag>
                  </div>
                </div>
                <div class="detail-rule-actions">
                  <el-button link type="primary" size="small" :icon="Edit" @click="editRule(rule)">{{ t('common.edit') }}</el-button>
                  <el-button link type="primary" size="small" :icon="Clock" @click="openRuleLogs(rule)">{{ t('jobLinks.logs') }}</el-button>
                  <el-button link type="danger" size="small" :icon="Delete" @click="removeRule(rule)">{{ t('common.delete') }}</el-button>
                </div>
              </div>
            </div>
          </div>
        </template>

        <template v-else-if="selectedEdge">
          <div class="detail-head">
            <div class="detail-title">
              <strong>{{ jobFullLabel(selectedEdge.source) }}</strong>
              <span class="detail-arrow">→</span>
              <strong>{{ jobFullLabel(selectedEdge.target) }}</strong>
            </div>
            <el-button link size="small" :icon="RefreshRight" @click="clearSelection">{{ t('jobLinks.clearSelection') }}</el-button>
          </div>
          <div class="detail-edge-rules">
            <div v-for="rule in selectedEdge.rules" :key="rule.id" class="detail-rule">
              <div class="detail-rule-info">
                <div class="detail-rule-main">
                  <el-tag size="small" :type="rule.condition === 'success' ? 'success' : 'primary'" effect="plain">
                    {{ conditionText(rule.condition) }}
                  </el-tag>
                  <span class="detail-rule-meta">{{ timingText(rule.minutes) }}</span>
                </div>
                <div v-if="rule.targets.length > 1" class="detail-rule-targets">
                  <span class="detail-rule-meta">{{ t('jobLinks.ruleTargets') }}:</span>
                  <el-tag v-for="targetId in rule.targets" :key="targetId" size="small" type="info" effect="plain">
                    {{ jobFullLabel(targetId) }}
                  </el-tag>
                </div>
              </div>
              <div class="detail-rule-actions">
                <el-button link type="primary" size="small" :icon="Edit" @click="editRule(rule)">{{ t('common.edit') }}</el-button>
                <el-button link type="primary" size="small" :icon="Clock" @click="openRuleLogs(rule)">{{ t('jobLinks.logs') }}</el-button>
                <el-button link type="danger" size="small" :icon="Delete" @click="removeRule(rule)">{{ t('common.delete') }}</el-button>
              </div>
            </div>
          </div>
        </template>

        <p v-else class="detail-hint">{{ t('jobLinks.overviewHint') }}</p>
      </div>
    </template>
  </div>
</template>

<style scoped>
.job-link-graph {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.graph-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
}

.graph-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 16px;
}

.graph-summary {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-primary);
}

.graph-legend {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 12px;
  color: var(--text-secondary);
}

.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.legend-line {
  display: inline-block;
  width: 20px;
  height: 0;
  border-top: 2px solid var(--el-color-primary);
}

.legend-line.is-success {
  border-top-color: var(--el-color-success);
}

.legend-line.is-delayed {
  border-top-color: var(--text-secondary);
  border-top-style: dashed;
}

.graph-viewport {
  position: relative;
  height: min(42vh, 360px);
  min-height: 220px;
  overflow: auto;
  border: 1px solid var(--border-color);
  border-radius: 10px;
  background-color: var(--background-color);
  background-image: radial-gradient(var(--border-color) 1px, transparent 1px);
  background-size: 18px 18px;
  cursor: grab;
  user-select: none;
}

.graph-viewport.is-dragging {
  cursor: grabbing;
}

.graph-stage {
  min-width: 100%;
  min-height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
}

.graph-svg {
  display: block;
  flex-shrink: 0;
}

.arrow-finished { fill: var(--el-color-primary); }
.arrow-success { fill: var(--el-color-success); }
.arrow-mixed { fill: var(--el-color-warning); }

.graph-edge-group {
  cursor: pointer;
  transition: opacity 0.18s ease;
}

.graph-edge-group:focus {
  outline: none;
}

.graph-edge-group:focus-visible .edge-badge-bg {
  stroke: var(--el-color-primary);
  stroke-width: 2;
}

.graph-edge-group.is-dimmed {
  opacity: 0.22;
}

.edge-hit {
  fill: none;
  stroke: transparent;
  stroke-width: 16;
}

.edge-line {
  fill: none;
  stroke-width: 2;
  transition: stroke-width 0.18s ease;
}

.graph-edge-group.tone-finished .edge-line { stroke: var(--el-color-primary); }
.graph-edge-group.tone-success .edge-line { stroke: var(--el-color-success); }
.graph-edge-group.tone-mixed .edge-line { stroke: var(--el-color-warning); }
.graph-edge-group.is-delayed .edge-line { stroke-dasharray: 6 4; }

.graph-edge-group:hover .edge-line,
.graph-edge-group.is-highlighted .edge-line,
.graph-edge-group.is-selected .edge-line {
  stroke-width: 2.8;
}

.edge-badge-bg {
  fill: var(--home-item-background-color);
  stroke: var(--border-color);
  stroke-width: 1;
}

.graph-edge-group.tone-finished.is-selected .edge-badge-bg,
.graph-edge-group.tone-finished:hover .edge-badge-bg {
  stroke: var(--el-color-primary);
}

.graph-edge-group.tone-success.is-selected .edge-badge-bg,
.graph-edge-group.tone-success:hover .edge-badge-bg {
  stroke: var(--el-color-success);
}

.graph-edge-group.tone-mixed.is-selected .edge-badge-bg,
.graph-edge-group.tone-mixed:hover .edge-badge-bg {
  stroke: var(--el-color-warning);
}

.edge-badge-text {
  font-size: 11px;
  font-weight: 500;
  fill: var(--text-secondary);
}

.graph-node {
  cursor: pointer;
  transition: opacity 0.18s ease;
}

.graph-node.is-dimmed {
  opacity: 0.25;
}

.node-card {
  fill: var(--home-item-background-color);
  stroke: var(--border-color);
  stroke-width: 1.25;
  filter: drop-shadow(0 2px 6px rgba(15, 23, 42, 0.08));
  transition: stroke 0.18s ease, stroke-width 0.18s ease;
}

.graph-node:hover .node-card,
.graph-node.is-selected .node-card {
  stroke: var(--el-color-primary);
  stroke-width: 2;
}

.graph-node:focus {
  outline: none;
}

.graph-node:focus-visible .node-card {
  stroke: var(--el-color-primary);
  stroke-width: 2.4;
}

.graph-node.role-root .node-accent { fill: var(--el-color-primary); }
.graph-node.role-relay .node-accent { fill: var(--el-color-warning); }
.graph-node.role-leaf .node-accent { fill: var(--el-color-success); }

.node-id {
  font-size: 11px;
  font-weight: 600;
  fill: var(--el-color-primary);
}

.node-role {
  font-size: 11px;
  fill: var(--text-muted);
}

.node-name {
  font-size: 13px;
  font-weight: 600;
  fill: var(--text-primary);
}

.graph-detail {
  padding: 10px 14px;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  background: var(--background-color);
  font-size: 13px;
}

.detail-hint {
  margin: 0;
  color: var(--text-secondary);
  font-size: 12px;
}

.detail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
  flex-wrap: wrap;
}

.detail-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  color: var(--text-primary);
}

.detail-arrow {
  color: var(--text-muted);
}

.detail-columns {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 16px;
}

.detail-col {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.detail-col-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
}

.detail-empty {
  font-size: 12px;
  color: var(--text-muted);
}

.detail-edge-rules {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.detail-rule {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 6px 10px;
  border-radius: 6px;
  background: var(--home-item-background-color);
  border: 1px solid var(--border-color);
  flex-wrap: wrap;
}

.detail-rule-info {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
  flex: 1;
}

.detail-rule-main,
.detail-rule-targets {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  color: var(--text-primary);
}

.detail-rule-meta {
  font-size: 12px;
  color: var(--text-secondary);
}

.detail-rule-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
  white-space: nowrap;
}

.detail-rule-actions .el-button {
  margin-left: 0;
}

@media (max-width: 768px) {
  .detail-columns {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
