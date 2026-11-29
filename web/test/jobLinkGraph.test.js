import test from 'node:test';
import assert from 'node:assert/strict';

import {
  buildJobLinkGraph,
  estimatePillWidth,
  getConnectedSubgraph,
  truncateDisplayText,
} from '../src/utils/jobLinkGraph.js';

const sampleJobs = [
  { id: 1, remark: '照片备份' },
  { id: 2, remark: '云端归档' },
  { id: 3, remark: '离线加密' },
  { id: 4, remark: '日志清理' },
  { id: 5, remark: '独立文档同步' },
  { id: 6, remark: '文档备份' },
  { id: 7, remark: '未关联作业' },
];

test('returns empty graph when no link rules exist', () => {
  const empty = buildJobLinkGraph([], sampleJobs);
  assert.deepEqual(empty.nodes, []);
  assert.deepEqual(empty.edges, []);
  assert.equal(empty.ruleCount, 0);
  assert.equal(empty.componentCount, 0);
});

test('layers DAG chains left-to-right, omits unlinked jobs, and separates components', () => {
  const rules = [
    { id: 10, source: 1, condition: 'finished', minutes: 0, targets: [2, 3] },
    { id: 11, source: 2, condition: 'success', minutes: 5, targets: [4] },
    { id: 12, source: 3, condition: 'success', minutes: 0, targets: [4] },
    { id: 13, source: 5, condition: 'finished', minutes: 10, targets: [6] },
  ];
  const graph = buildJobLinkGraph(rules, sampleJobs);

  assert.equal(graph.nodes.length, 6);
  assert.equal(graph.nodes.some(n => n.id === 7), false);
  assert.equal(graph.componentCount, 2);
  assert.equal(graph.ruleCount, 4);

  const byId = new Map(graph.nodes.map(n => [n.id, n]));
  assert.equal(byId.get(1).col, 0);
  assert.equal(byId.get(1).role, 'root');
  assert.equal(byId.get(2).col, 1);
  assert.equal(byId.get(2).role, 'relay');
  assert.equal(byId.get(3).col, 1);
  assert.equal(byId.get(4).col, 2);
  assert.equal(byId.get(4).role, 'leaf');

  // Nodes in component 2 are placed below component 1 without overlapping.
  const comp1MaxY = Math.max(...graph.nodes.filter(n => n.componentIndex === 0).map(n => n.y + n.height));
  const comp2MinY = Math.min(...graph.nodes.filter(n => n.componentIndex === 1).map(n => n.y));
  assert.ok(comp2MinY > comp1MaxY);

  // Every node stays within the computed canvas bounds.
  for (const node of graph.nodes) {
    assert.ok(node.x >= 0 && node.x + node.width <= graph.width);
    assert.ok(node.y >= 0 && node.y + node.height <= graph.height);
  }
});

test('aggregates multiple rules on the same source-target pair and arches skip edges around intermediate nodes', () => {
  const rules = [
    { id: 1, source: 1, condition: 'finished', minutes: 0, targets: [2] },
    { id: 2, source: 2, condition: 'success', minutes: 0, targets: [3] },
    { id: 3, source: 1, condition: 'success', minutes: 15, targets: [3] },
    { id: 4, source: 1, condition: 'finished', minutes: 5, targets: [3] },
  ];
  const graph = buildJobLinkGraph(rules, sampleJobs);

  const skipEdge = graph.edges.find(e => e.id === '1->3');
  assert.ok(skipEdge);
  assert.equal(skipEdge.rules.length, 2);
  assert.equal(skipEdge.tone, 'mixed');
  assert.equal(skipEdge.hasDelay, true);

  // Node 2 lies directly between node 1 and node 3, so edge 1->3 arches above/below it.
  const middleNode = graph.nodes.find(n => n.id === 2);
  const middleCenterY = middleNode.y + middleNode.height / 2;
  assert.ok(Math.abs(skipEdge.labelY - middleCenterY) >= 24);
  assert.ok(skipEdge.labelY > 0 && skipEdge.labelY < graph.height);
});

test('computes upstream and downstream highlighted subgraph and handles cycles safely', () => {
  const rules = [
    { id: 1, source: 1, condition: 'finished', minutes: 0, targets: [2] },
    { id: 2, source: 2, condition: 'success', minutes: 0, targets: [3] },
    { id: 3, source: 5, condition: 'finished', minutes: 0, targets: [6] },
  ];
  const graph = buildJobLinkGraph(rules, sampleJobs);
  const sub = getConnectedSubgraph(graph, 2);
  assert.deepEqual([...sub.nodeIds].sort((a, b) => a - b), [1, 2, 3]);
  assert.deepEqual([...sub.edgeIds].sort(), ['1->2', '2->3']);

  // Hypothetical cycle should not loop infinitely.
  const cyclic = buildJobLinkGraph([
    { id: 1, source: 1, condition: 'finished', minutes: 0, targets: [2] },
    { id: 2, source: 2, condition: 'finished', minutes: 0, targets: [1] },
  ], sampleJobs);
  assert.equal(cyclic.nodes.length, 2);
  assert.equal(cyclic.edges.length, 2);
});

test('formats truncated labels and estimates badge widths cleanly', () => {
  assert.equal(truncateDisplayText('短名称', 20), '短名称');
  assert.equal(truncateDisplayText('这是一个非常非常长的作业名称用来测试截断', 12), '这是一个非常…');
  assert.ok(estimatePillWidth('完成 · 立即') >= 68);
  assert.ok(estimatePillWidth('完成 · 立即') <= 148);
});
