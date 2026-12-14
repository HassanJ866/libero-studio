const predicates = {
  eq: (a, b) => a === b,
  neq: (a, b) => a !== b,
  lt: (a, b) => a < b,
  leq: (a, b) => a <= b,
  gt: (a, b) => a > b,
  geq: (a, b) => a >= b,
};
const aggregations = {
  min: values => Math.min(...values),
  max: values => Math.max(...values),
  mean: values => values.reduce((sum, value) => sum + value, 0) / values.length,
  count: values => values.length,
  rate: (values, stamps) => values.length > 1 && stamps.at(-1) > stamps[0]
    ? (values.length - 1) / ((stamps.at(-1) - stamps[0]) / 1e9) : null,
};

export function comparison(condition, value) {
  return value == null ? false : predicates[condition.op || "eq"](value, condition.value);
}

export function matchesTopic(pattern, topic) {
  return pattern.endsWith("*") ? topic.startsWith(pattern.slice(0, -1)) : topic === pattern;
}

export function cluster(stamps, gap) {
  const ranges = [];
  for (const stamp of stamps) {
    const previous = ranges.at(-1);
    if (previous && stamp - previous[1] <= gap) previous[1] = stamp;
    else ranges.push([stamp, stamp]);
  }
  return ranges;
}

function* intersections(streams) {
  if (streams.some(stream => !stream.length)) return;
  const positions = streams.map(() => 0);
  for (;;) {
    let a = -Infinity, b = Infinity, earliest = 0;
    for (let i = 0; i < streams.length; i++) {
      const [start, end] = streams[i][positions[i]];
      a = Math.max(a, start);
      if (end < b) {
        b = end;
        earliest = i;
      }
    }
    if (a <= b) yield [a, b];
    if (++positions[earliest] === streams[earliest].length) return;
  }
}

function* combinations(choices, selected = []) {
  if (selected.length === choices.length) {
    yield selected;
    return;
  }
  for (const choice of choices[selected.length]) yield* combinations(choices, [...selected, choice]);
}

function scopeFor(windows) {
  if (windows == null) return null;
  const records = new Map();
  for (const window of windows) {
    if (!records.has(window.name)) records.set(window.name, []);
    records.get(window.name).push([Number(window.start_ns), Number(window.end_ns)]);
  }
  for (const [name, bounds] of records) {
    const merged = [];
    for (const [a, b] of bounds.sort((x, y) => x[0] - y[0] || x[1] - y[1])) {
      const last = merged.at(-1);
      if (last && a <= last[1]) last[1] = Math.max(last[1], b);
      else merged.push([a, b]);
    }
    records.set(name, merged);
  }
  return records;
}

function conditionsFor(fields, conditions) {
  if (!Array.isArray(conditions) || conditions.length < 1 || conditions.length > 6) {
    throw Error("Choose between one and six conditions");
  }
  const groups = new Map();
  for (const condition of conditions) {
    const field = fields.find(item => item.id === condition.field);
    if (!field) throw Error("Unknown query field");
    if (!Object.hasOwn(predicates, condition.op || "eq")) throw Error("Unsupported query operator");
    if (field.kind === "boolean" ? typeof condition.value !== "boolean" : !Number.isFinite(condition.value)) {
      throw Error(field.kind === "boolean" ? "Boolean field requires true or false" : "Numeric field requires a finite number");
    }
    const aggregate = Boolean(condition.aggregate);
    if (aggregate && (!Object.hasOwn(aggregations, condition.aggregate) || field.kind === "boolean" || /\.\d/.test(field.path))) {
      throw Error("Unsupported aggregation for this field");
    }
    const key = field.topic + (aggregate ? " aggregate" : "");
    if (!groups.has(key)) groups.set(key, {topic: field.topic, aggregate, conditions: []});
    groups.get(key).conditions.push({field, condition});
  }
  return [...groups.values()];
}

const py = value => typeof value === "boolean" ? (value ? "True" : "False") : JSON.stringify(value);
function nativeRecipe(groups, records, request, scope, gap, minimum) {
  if (!records.length) return "# No recordings are inside the selected scope.\n";
  const bounds = Object.fromEntries(scope || []);
  const lines = [
    "# Reproduce this browser query in the local Mosaico archive.",
    "import json",
    "from itertools import product",
    "from mosaicolabs import MosaicoClient, QuerySequence, QueryTopic, QueryOntologyCatalog, Pose, RobotJoint",
    "from libero_native.semantic import LiberoCommand, LiberoMotion, LiberoObjectMotion, LiberoOutcome",
    "",
    "BOUNDS = " + py(bounds),
    "MINIMUM = " + py(minimum),
    "GAP_NS = " + py(gap),
    "",
    "def emit(name, start, end, topics):",
    "    for left, right in BOUNDS.get(name, [] if BOUNDS else [[start, end]]):",
    "        a, b = max(start, left), min(end, right)",
    "        if a < b and (b-a)/1e9 + 1e-9 >= MINIMUM:",
    "            print(json.dumps(dict(name=name, start_ns=str(a), end_ns=str(b), topics=topics)))",
    "",
    "with MosaicoClient.connect('localhost', 6726) as client:",
    "    scope = QuerySequence().with_user_metadata('libero.demo', eq='demo_0')",
    "    scope.with_user_metadata('libero.bddl', in_=" + py([...new Set(records.map(r => r.bddl))].sort()) + ")",
    ...request.name ? ["    scope.with_name(" + py(request.name) + ")"] : [],
    "    groups = []",
  ];
  for (const group of groups) {
    const expressions = group.conditions.map(({field, condition}) => {
      const path = field.path.split(".").map(part => /^\d+$/.test(part) ? "[" + part + "]" : "." + part).join("");
      const aggregation = condition.aggregate ? "." + condition.aggregate + "()" : "";
      return field.ontology + ".Q" + path + aggregation + "." + (condition.op || "eq") + "(" + py(condition.value) + ")";
    });
    const matcher = group.topic.endsWith("*") ? "with_name_match" : "with_name";
    lines.push("    result = client.query(scope, QueryTopic()." + matcher + "(" + py(group.topic) +
      "), QueryOntologyCatalog(" + expressions.join(", ") + "))",
    "    if result is None: raise RuntimeError('Mosaico query failed')",
    "    groups.append((" + py(group.aggregate) + ", {item.sequence.name: item for item in result}))");
  }
  lines.push(
    "    for name in sorted(set.intersection(*(set(items) for _, items in groups))):",
    "        sequence = client.sequence_handler(name)",
    "        try:",
    "            period = round(1e9 / sequence.user_metadata['libero']['fps'])",
    "            end = sequence.timestamp_ns_max + period",
    "            choices = [items[name].topics for aggregate, items in groups if not aggregate]",
    "            if not choices: emit(name, sequence.timestamp_ns_min, end, [])",
    "            for topics in product(*choices) if choices else []:",
    "                if len(topics) == 1: windows = topics[0].clusterize(clustering_dt_ns=GAP_NS)",
    "                else: windows = topics[0].intersect(*topics[1:], override_clustering_dt_ns=GAP_NS)",
    "                for window in windows:",
    "                    emit(name, window.timerange.start, min(window.timerange.end + period, end), [t.name for t in topics])",
    "        finally:",
    "            sequence.close()",
  );
  return lines.join("\n") + "\n";
}

export function findWindows(catalog, index, request) {
  const started = performance.now();
  const minimum = Number(request.minimum ?? 0);
  const gap = Math.round(Number(request.gap ?? 0.051) * 1e9);
  if (!Number.isFinite(minimum) || minimum < 0 || minimum > 120) throw Error("Invalid minimum duration");
  if (!Number.isSafeInteger(gap) || gap < 1e6 || gap > 2e9) throw Error("Gap tolerance must be between .001 and 2 seconds");
  const groups = conditionsFor(catalog.fields, request.conditions);
  const scope = scopeFor(request.scope_windows);
  if (request.name && !catalog.recordings.some(r => r.name === request.name)) {
    throw Error("Recording is outside the imported four-suite catalog");
  }
  const records = catalog.recordings.filter(r => (!request.suite || r.suite === request.suite)
    && (!request.name || r.name === request.name) && (!request.task || r.task === request.task) && (!scope || scope.has(r.name)));
  const windows = [];
  for (const record of records) {
    const series = index[record.name];
    const stamps = series.stamps.map(Number);
    const choices = [];
    let hit = true;
    for (const group of groups) {
      const topics = Object.entries(series.topics).filter(([name]) => matchesTopic(group.topic, name));
      if (group.aggregate) {
        if (!topics.some(([, columns]) => group.conditions.every(({field, condition}) =>
          comparison(condition, aggregations[condition.aggregate](columns[field.id], stamps))))) hit = false;
      } else {
        const matches = topics.map(([name, columns]) => ({
          name,
          ranges: cluster(stamps.filter((_, i) => group.conditions.every(({field, condition}) =>
            comparison(condition, columns[field.id][i]))), gap),
        })).filter(topic => topic.ranges.length);
        if (!matches.length) hit = false;
        choices.push(matches);
      }
      if (!hit) break;
    }
    if (!hit) continue;
    const period = Math.round(1e9 / record.fps);
    const limit = Number(record.end_ns);
    function add(start, end, topics, kind) {
      const ranges = scope ? scope.get(record.name) : [[start, end]];
      for (const [a, b] of ranges) {
        const lower = Math.max(a, start), upper = Math.min(b, end);
        if (lower < upper && (kind === "recording" && !scope || (upper - lower) / 1e9 + 1e-9 >= minimum)) {
          windows.push({name: record.name, start_ns: String(lower), end_ns: String(upper), topics, kind});
        }
      }
    }
    if (!choices.length) add(Number(record.start_ns), limit, [], "recording");
    else {
      if (choices.reduce((count, items) => count * items.length, 1) > 100) {
        throw Error("Too many topic combinations; narrow the object query");
      }
      for (const topics of combinations(choices)) {
        const names = topics.map(topic => topic.name);
        for (const [start, end] of intersections(topics.map(topic => topic.ranges))) {
          add(start, Math.min(end + period, limit), names, "window");
        }
      }
    }
  }
  const cmp = (a, b) => a < b ? -1 : a > b ? 1 : 0;
  windows.sort((a, b) => cmp(a.name, b.name) || Number(a.start_ns) - Number(b.start_ns)
    || cmp(a.topics.join("\0"), b.topics.join("\0")));
  const {scope_windows, ...query} = request;
  return {windows, query, matched_recordings: new Set(windows.map(window => window.name)).size,
    searched_recordings: records.length, revision: catalog.revision, native_calls: 0,
    elapsed_ms: Math.round((performance.now() - started) * 10) / 10, engine: "Browser archive query",
    recipe: nativeRecipe(groups, records, request, scope, gap, minimum)};
}
