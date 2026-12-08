---
layout: default
title: Reliability
permalink: /dashboard/reliability/
---
{% assign d = site.data.dashboard %}{% assign t = d.totals %}{% assign f = site.data.failures %}

<div class="page-content dashboard" markdown="0">

<h1>Reliability</h1>
{% include dashnav.html %}

<section class="cards">
  <div class="card">
    <span class="card-value">{{ t.days_succeeded | default: 0 }}</span>
    <span class="card-label">Clean days</span>
    <span class="card-sub">since run tracking began</span>
  </div>
  <div class="card">
    <span class="card-value">{{ t.days_degraded | default: 0 }}</span>
    <span class="card-label">Degraded days</span>
  </div>
  <div class="card">
    <span class="card-value">{{ t.days_failed_ever | default: 0 }}</span>
    <span class="card-label">Failed days (ever)</span>
    <span class="card-sub">{{ t.days_repaired | default: 0 }} repaired</span>
  </div>
  {% if f %}
  <div class="card">
    <span class="card-value">{{ f.counts.failed_not_backfilled | size | default: 0 }}</span>
    <span class="card-label">Failed, not repaired</span>
    <span class="card-sub">from the failure log</span>
  </div>
  <div class="card">
    <span class="card-value">{{ f.counts.backfilled | default: 0 }}</span>
    <span class="card-label">Backfilled days</span>
  </div>
  {% endif %}
</section>

<h2>Failures</h2>
{% if f %}
<p class="chart-note">
  <strong>Last updated {{ f.generated_at | date: "%b %-d, %Y" }}.</strong>
  Every failed or degraded run on record. <em>Failed</em> means no regular run that day
  succeeded, <em>recovered same day</em> means a later run that day succeeded, and
  <em>degraded</em> means the brief shipped with a degraded stage.
  {{ f.counts.failed | default: 0 }} failed day(s),
  {{ f.counts.backfilled | default: 0 }} backfilled,
  {{ f.counts.failed_and_backfilled | default: 0 }} repaired.
  Full detail on the <a href="{{ '/failures/' | relative_url }}">failure log</a>.
</p>

{% if f.problems and f.problems.size > 0 %}
<div class="table-wrap table-full">
<table class="dash-table">
  <thead><tr><th>Date</th><th>Result</th><th>What went wrong</th><th>Run</th><th>Backfilled</th><th>Fix</th></tr></thead>
  <tbody>
  {% for row in f.problems %}
    <tr>
      <td>{{ row.date }}</td>
      <td>
        {% if row.kind == "recovered" %}<span class="badge badge-recovered">recovered same day</span>{% else %}<span class="badge badge-{{ row.kind }}">{{ row.kind }}</span>{% endif %}
        {% if row.backfill %}<br><span class="card-sub">backfill run</span>{% endif %}
      </td>
      <td class="wrap">
        {% if row.stages.size > 0 %}{{ row.stages | join: ", " }}{% else %}not recorded{% endif %}
        {% if row.errors.size > 0 %}<br><span class="funnel-err">{{ row.errors | join: "; " | truncate: 160 }}</span>{% endif %}
      </td>
      <td>{% if row.run_url %}<a href="{{ row.run_url }}" rel="noopener">{{ row.run_id | default: "run" }}</a>{% else %}{{ row.run_id }}{% endif %}</td>
      <td>{% if row.kind == "failed" %}{% if row.backfilled %}yes{% else %}no{% endif %}{% endif %}</td>
      <td>{% if row.backfill_commit %}<a href="{{ row.backfill_commit.url }}" rel="noopener">{{ row.backfill_commit.short }}</a>{% endif %}</td>
    </tr>
  {% endfor %}
  </tbody>
</table>
</div>
{% else %}
<p class="chart-note">No failed or degraded runs recorded.</p>
{% endif %}

{% if f.counts.failed_not_backfilled.size > 0 %}
<h3>Failed and not repaired</h3>
<p class="chart-note">{{ f.counts.failed_not_backfilled | join: ", " }}</p>
{% endif %}
{% if f.counts.backfilled_without_failed.size > 0 %}
<h3>Backfilled without a recorded failure</h3>
<p class="chart-note">{{ f.counts.backfilled_without_failed | join: ", " }}</p>
{% endif %}
{% else %}
<p class="chart-note">No failure data yet. See the <a href="{{ '/failures/' | relative_url }}">failure log</a>.</p>
{% endif %}

</div>
