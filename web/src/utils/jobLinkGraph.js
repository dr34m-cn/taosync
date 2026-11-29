export const NODE_WIDTH = 192;
export const NODE_HEIGHT = 64;
export const COL_GAP = 152;
export const ROW_GAP = 32;
export const COMPONENT_GAP = 52;
export const PADDING_X = 36;
export const PADDING_Y = 36;

function estimateTextWidth(text) {
  let units = 0;
  for (const ch of String(text || '')) {
    units += ch.codePointAt(0) > 0x7f ? 1.85 : 1;
  }
  return units;
}

export function estimatePillWidth(text, minWidth = 68, maxWidth = 148) {
  const estimated = Math.ceil(estimateTextWidth(text) * 6.8 + 18);
  return Math.max(minWidth, Math.min(maxWidth, estimated));
}

export function truncateDisplayText(text, maxUnits = 20) {
  const value = String(text || '').trim();
  if (!value) return '';
  let units = 0;
  let out = '';
  for (const ch of value) {
    const w = ch.codePointAt(0) > 0x7f ? 2 : 1;
    if (units + w > maxUnits) {
      return `${out.trimEnd()}…`;
    }
    units += w;
    out += ch;
  }
  return out;
}

function findConnectedComponents(nodeIds, edges) {
  const undirected = new Map();
  for (const id of nodeIds) undirected.set(id, new Set());
  for (const edge of edges) {
    undirected.get(edge.source)?.add(edge.target);
    undirected.get(edge.target)?.add(edge.source);
  }
  const visited = new Set();
  const components = [];
  const sortedIds = [...nodeIds].sort((a, b) => a - b);
  for (const start of sortedIds) {
    if (visited.has(start)) continue;
    const comp = [];
    const queue = [start];
    visited.add(start);
    while (queue.length) {
      const curr = queue.shift();
      comp.push(curr);
      for (const next of [...(undirected.get(curr) || [])].sort((a, b) => a - b)) {
        if (!visited.has(next)) {
          visited.add(next);
          queue.push(next);
        }
      }
    }
    comp.sort((a, b) => a - b);
    components.push(comp);
  }
  components.sort((a, b) => (b.length - a.length) || (a[0] - b[0]));
  return components;
}

function assignComponentLayers(compIds, outgoing, incoming) {
  const compSet = new Set(compIds);
  const remainingIn = new Map();
  const layer = new Map();
  for (const id of compIds) {
    const preds = [...(incoming.get(id) || [])].filter(p => compSet.has(p));
    remainingIn.set(id, preds.length);
    layer.set(id, 0);
  }

  const queue = compIds.filter(id => remainingIn.get(id) === 0).sort((a, b) => a - b);
  const visited = new Set();

  while (queue.length) {
    const curr = queue.shift();
    visited.add(curr);
    const currLayer = layer.get(curr);
    const nexts = [...(outgoing.get(curr) || [])].filter(n => compSet.has(n)).sort((a, b) => a - b);
    for (const next of nexts) {
      layer.set(next, Math.max(layer.get(next), currLayer + 1));
      const left = remainingIn.get(next) - 1;
      remainingIn.set(next, left);
      if (left === 0) {
        queue.push(next);
      }
    }
  }

  // Fallback for any hypothetical cycle so layout always terminates cleanly.
  if (visited.size < compIds.length) {
    let nextLayer = Math.max(0, ...layer.values()) + (visited.size > 0 ? 1 : 0);
    for (const id of compIds) {
      if (!visited.has(id)) {
        layer.set(id, nextLayer);
        nextLayer += 1;
      }
    }
  }

  const maxLayer = Math.max(0, ...layer.values());
  const columns = Array.from({ length: maxLayer + 1 }, () => []);
  for (const id of compIds) {
    columns[layer.get(id)].push(id);
  }
  for (const col of columns) {
    col.sort((a, b) => a - b);
  }

  // Barycenter sweeps to minimize edge crossings across columns.
  const indexMap = () => {
    const map = new Map();
    for (const col of columns) {
      col.forEach((id, idx) => map.set(id, idx));
    }
    return map;
  };

  const sortByNeighbors = (col, neighborMap, allowedPredOrSucc) => {
    const pos = indexMap();
    col.sort((a, b) => {
      const avg = id => {
        const neighbors = [...(neighborMap.get(id) || [])].filter(n => allowedPredOrSucc.has(n));
        if (!neighbors.length) return Number.POSITIVE_INFINITY;
        return neighbors.reduce((sum, n) => sum + (pos.get(n) ?? 0), 0) / neighbors.length;
      };
      const diff = avg(a) - avg(b);
      if (Number.isFinite(diff) && Math.abs(diff) > 1e-6) return diff;
      return a - b;
    });
  };

  for (let pass = 0; pass < 2; pass += 1) {
    const seenLeft = new Set(columns[0]);
    for (let c = 1; c < columns.length; c += 1) {
      sortByNeighbors(columns[c], incoming, seenLeft);
      columns[c].forEach(id => seenLeft.add(id));
    }
    const seenRight = new Set(columns[columns.length - 1]);
    for (let c = columns.length - 2; c >= 0; c -= 1) {
      sortByNeighbors(columns[c], outgoing, seenRight);
      columns[c].forEach(id => seenRight.add(id));
    }
  }

  return columns;
}

function cubicMidpoint(x1, y1, cx1, cy1, cx2, cy2, x2, y2) {
  return {
    x: 0.125 * x1 + 0.375 * cx1 + 0.375 * cx2 + 0.125 * x2,
    y: 0.125 * y1 + 0.375 * cy1 + 0.375 * cy2 + 0.125 * y2,
  };
}

export function buildJobLinkGraph(rules = [], jobs = []) {
  const safeRules = Array.isArray(rules) ? rules : [];
  const safeJobs = Array.isArray(jobs) ? jobs : [];
  const jobMap = new Map();
  for (const job of safeJobs) {
    if (job && job.id != null) {
      jobMap.set(job.id, String(job.remark || ''));
    }
  }

  const nodeIdSet = new Set();
  const edgeMap = new Map();
  let activeRuleCount = 0;

  for (const rule of safeRules) {
    if (!rule || rule.source == null || !Array.isArray(rule.targets) || !rule.targets.length) {
      continue;
    }
    activeRuleCount += 1;
    nodeIdSet.add(rule.source);
    const seenTargets = new Set();
    for (const target of rule.targets) {
      if (target == null || seenTargets.has(target)) continue;
      seenTargets.add(target);
      nodeIdSet.add(target);
      const edgeId = `${rule.source}->${target}`;
      if (!edgeMap.has(edgeId)) {
        edgeMap.set(edgeId, {
          id: edgeId,
          source: rule.source,
          target,
          rules: [],
        });
      }
      edgeMap.get(edgeId).rules.push({
        id: rule.id,
        source: rule.source,
        targets: [...rule.targets],
        condition: rule.condition === 'success' ? 'success' : 'finished',
        minutes: Number(rule.minutes) > 0 ? Number(rule.minutes) : 0,
      });
    }
  }

  if (!nodeIdSet.size || !edgeMap.size) {
    return {
      nodes: [],
      edges: [],
      width: 0,
      height: 0,
      ruleCount: 0,
      componentCount: 0,
    };
  }

  const outgoing = new Map();
  const incoming = new Map();
  for (const id of nodeIdSet) {
    outgoing.set(id, new Set());
    incoming.set(id, new Set());
  }

  const rawEdges = [...edgeMap.values()].map(edge => {
    edge.rules.sort((a, b) => (a.id ?? 0) - (b.id ?? 0));
    outgoing.get(edge.source).add(edge.target);
    incoming.get(edge.target).add(edge.source);
    const hasSuccess = edge.rules.some(r => r.condition === 'success');
    const hasFinished = edge.rules.some(r => r.condition !== 'success');
    const tone = hasSuccess && hasFinished ? 'mixed' : (hasSuccess ? 'success' : 'finished');
    const hasDelay = edge.rules.some(r => r.minutes > 0);
    return {
      ...edge,
      tone,
      hasDelay,
      primaryRule: edge.rules[0],
    };
  });

  const components = findConnectedComponents(nodeIdSet, rawEdges);
  const nodeMap = new Map();
  const nodes = [];
  let cursorY = PADDING_Y;
  let maxRight = 0;

  components.forEach((compIds, componentIndex) => {
    const columns = assignComponentLayers(compIds, outgoing, incoming);
    const maxRows = Math.max(1, ...columns.map(col => col.length));
    const compHeight = maxRows * NODE_HEIGHT + (maxRows - 1) * ROW_GAP;

    columns.forEach((col, colIdx) => {
      const colHeight = col.length * NODE_HEIGHT + (col.length - 1) * ROW_GAP;
      const startY = cursorY + (compHeight - colHeight) / 2;
      col.forEach((id, rowIdx) => {
        const x = PADDING_X + colIdx * (NODE_WIDTH + COL_GAP);
        const y = startY + rowIdx * (NODE_HEIGHT + ROW_GAP);
        const inDegree = incoming.get(id).size;
        const outDegree = outgoing.get(id).size;
        const role = inDegree === 0 ? 'root' : (outDegree === 0 ? 'leaf' : 'relay');
        const remark = jobMap.get(id) || '';
        const node = {
          id,
          remark,
          x,
          y,
          width: NODE_WIDTH,
          height: NODE_HEIGHT,
          col: colIdx,
          row: rowIdx,
          componentIndex,
          inDegree,
          outDegree,
          role,
        };
        nodeMap.set(id, node);
        nodes.push(node);
        maxRight = Math.max(maxRight, x + NODE_WIDTH);
      });
    });

    cursorY += compHeight + COMPONENT_GAP;
  });

  const skipArcCounter = new Map();
  let minY = PADDING_Y;
  let maxY = Math.max(PADDING_Y, cursorY - COMPONENT_GAP);

  const edges = rawEdges.map(edge => {
    const src = nodeMap.get(edge.source);
    const dst = nodeMap.get(edge.target);
    const x1 = src.x + src.width;
    const y1 = src.y + src.height / 2;
    const x2 = dst.x - 4;
    const y2 = dst.y + dst.height / 2;
    const colSpan = dst.col - src.col;

    let arcOffset = 0;
    if (colSpan > 1) {
      const obstructed = nodes.some(other => {
        if (other.componentIndex !== src.componentIndex) return false;
        if (other.col <= src.col || other.col >= dst.col) return false;
        const ratio = (other.col - src.col) / colSpan;
        const lineY = y1 + (y2 - y1) * ratio;
        const otherCenterY = other.y + other.height / 2;
        return Math.abs(otherCenterY - lineY) < NODE_HEIGHT * 0.72;
      });
      if (obstructed) {
        const corridorKey = `${src.componentIndex}:${Math.round((y1 + y2) / 2)}`;
        const idx = skipArcCounter.get(corridorKey) || 0;
        skipArcCounter.set(corridorKey, idx + 1);
        const sign = idx % 2 === 0 ? -1 : 1;
        const level = Math.floor(idx / 2);
        arcOffset = sign * (62 + level * 34);
      }
    } else if (colSpan <= 0) {
      arcOffset = -72;
    }

    let cx1;
    let cy1;
    let cx2;
    let cy2;
    if (colSpan <= 0) {
      const loopY = Math.min(y1, y2) + arcOffset;
      cx1 = x1 + 64;
      cy1 = loopY;
      cx2 = x2 - 64;
      cy2 = loopY;
    } else if (arcOffset !== 0) {
      const dx = Math.max(56, (x2 - x1) * 0.32);
      cx1 = x1 + dx;
      cy1 = y1 + arcOffset;
      cx2 = x2 - dx;
      cy2 = y2 + arcOffset;
    } else {
      const dx = Math.max(48, (x2 - x1) * 0.45);
      cx1 = x1 + dx;
      cy1 = y1;
      cx2 = x2 - dx;
      cy2 = y2;
    }

    const mid = cubicMidpoint(x1, y1, cx1, cy1, cx2, cy2, x2, y2);
    minY = Math.min(minY, mid.y - 24, cy1 - 12, cy2 - 12);
    maxY = Math.max(maxY, mid.y + 24, cy1 + 12, cy2 + 12);

    return {
      ...edge,
      x1,
      y1,
      cx1,
      cy1,
      cx2,
      cy2,
      x2,
      y2,
      labelX: mid.x,
      labelY: mid.y,
      path: `M ${x1} ${y1} C ${cx1} ${cy1}, ${cx2} ${cy2}, ${x2} ${y2}`,
    };
  });

  // Shift downward if an arched skip edge extended above the top padding.
  const shiftY = minY < PADDING_Y ? PADDING_Y - minY : 0;
  if (shiftY > 0) {
    for (const node of nodes) {
      node.y += shiftY;
    }
    for (const edge of edges) {
      edge.y1 += shiftY;
      edge.cy1 += shiftY;
      edge.cy2 += shiftY;
      edge.y2 += shiftY;
      edge.labelY += shiftY;
      edge.path = `M ${edge.x1} ${edge.y1} C ${edge.cx1} ${edge.cy1}, ${edge.cx2} ${edge.cy2}, ${edge.x2} ${edge.y2}`;
    }
    maxY += shiftY;
  }

  return {
    nodes,
    edges,
    width: Math.ceil(maxRight + PADDING_X),
    height: Math.ceil(maxY + PADDING_Y),
    ruleCount: activeRuleCount,
    componentCount: components.length,
  };
}

export function getConnectedSubgraph(graph, focusNodeId) {
  const nodeIds = new Set();
  const edgeIds = new Set();
  if (!graph || focusNodeId == null) {
    return { nodeIds, edgeIds };
  }
  const hasNode = (graph.nodes || []).some(n => n.id === focusNodeId);
  if (!hasNode) {
    return { nodeIds, edgeIds };
  }

  const outEdges = new Map();
  const inEdges = new Map();
  for (const edge of graph.edges || []) {
    if (!outEdges.has(edge.source)) outEdges.set(edge.source, []);
    if (!inEdges.has(edge.target)) inEdges.set(edge.target, []);
    outEdges.get(edge.source).push(edge);
    inEdges.get(edge.target).push(edge);
  }

  nodeIds.add(focusNodeId);

  const walk = (startId, adj, nextKey) => {
    const seen = new Set([startId]);
    const queue = [startId];
    while (queue.length) {
      const curr = queue.shift();
      for (const edge of adj.get(curr) || []) {
        edgeIds.add(edge.id);
        const next = edge[nextKey];
        nodeIds.add(next);
        if (!seen.has(next)) {
          seen.add(next);
          queue.push(next);
        }
      }
    }
  };

  walk(focusNodeId, outEdges, 'target');
  walk(focusNodeId, inEdges, 'source');
  return { nodeIds, edgeIds };
}
