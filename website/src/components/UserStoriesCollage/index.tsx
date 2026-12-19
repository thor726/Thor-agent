import React, { useMemo, useState } from 'react';
import stories from '@site/src/data/userStories.json';
import styles from './styles.module.css';

interface Story {
  id: string;
  source: string;
  author: string;
  url: string;
  date: string;
  category: string;
  headline: string;
  quote: string;
  size: 'sm' | 'md' | 'lg';
}

const allStories = stories as Story[];

// Category → pretty label + accent colors (solid + soft fill + gradient top-strip)
const CATEGORIES: Record<
  string,
  { label: string; solid: string; soft: string; strip: string }
> = {
  'dev-workflow': {
    label: 'Dev Workflow',
    solid: '#FFD700',
    soft: 'rgba(255, 215, 0, 0.14)',
    strip: 'linear-gradient(90deg, #B8860B, #FFD700, #FFF0B3)',
  },
  'personal-assistant': {
    label: 'Personal Assistant',
    solid: '#FFE766',
    soft: 'rgba(255, 215, 0, 0.14)',
    strip: 'linear-gradient(90deg, #B8860B, #FFE766, #FFF0B3)',
  },
  'content-creation': {
    label: 'Content Creation',
    solid: '#D4AF37',
    soft: 'rgba(255, 215, 0, 0.14)',
    strip: 'linear-gradient(90deg, #B8860B, #D4AF37, #FFF0B3)',
  },
  'business-ops': {
    label: 'Business Ops',
    solid: '#B8860B',
    soft: 'rgba(255, 215, 0, 0.14)',
    strip: 'linear-gradient(90deg, #B8860B, #B8860B, #FFF0B3)',
  },
  trading: {
    label: 'Trading & Markets',
    solid: '#FFF0B3',
    soft: 'rgba(255, 215, 0, 0.16)',
    strip: 'linear-gradient(90deg, #B8860B, #FFF0B3, #FFF0B3)',
  },
  research: {
    label: 'Research',
    solid: '#8A6D00',
    soft: 'rgba(255, 215, 0, 0.14)',
    strip: 'linear-gradient(90deg, #B8860B, #8A6D00, #FFF0B3)',
  },
  creative: {
    label: 'Creative',
    solid: '#FFD700',
    soft: 'rgba(255, 215, 0, 0.14)',
    strip: 'linear-gradient(90deg, #B8860B, #FFD700, #FFF0B3)',
  },
  marketing: {
    label: 'Marketing',
    solid: '#FFE766',
    soft: 'rgba(255, 215, 0, 0.14)',
    strip: 'linear-gradient(90deg, #B8860B, #FFE766, #FFF0B3)',
  },
  integrations: {
    label: 'Integrations',
    solid: '#D4AF37',
    soft: 'rgba(255, 215, 0, 0.14)',
    strip: 'linear-gradient(90deg, #B8860B, #D4AF37, #FFF0B3)',
  },
  enterprise: {
    label: 'Enterprise',
    solid: '#B8B2A7',
    soft: 'rgba(255, 215, 0, 0.16)',
    strip: 'linear-gradient(90deg, #B8860B, #B8B2A7, #FFF0B3)',
  },
  messaging: {
    label: 'Messaging',
    solid: '#FFF0B3',
    soft: 'rgba(255, 215, 0, 0.14)',
    strip: 'linear-gradient(90deg, #B8860B, #FFF0B3, #FFF0B3)',
  },
  privacy: {
    label: 'Privacy & Self-Hosted',
    solid: '#A8A29E',
    soft: 'rgba(255, 215, 0, 0.16)',
    strip: 'linear-gradient(90deg, #B8860B, #A8A29E, #FFF0B3)',
  },
  'cost-optimization': {
    label: 'Cost Optimization',
    solid: '#FFD700',
    soft: 'rgba(255, 215, 0, 0.16)',
    strip: 'linear-gradient(90deg, #B8860B, #FFD700, #FFF0B3)',
  },
  meta: {
    label: 'Meta & Ecosystem',
    solid: '#FFF8DC',
    soft: 'rgba(255, 215, 0, 0.14)',
    strip: 'linear-gradient(90deg, #B8860B, #FFF8DC, #FFF0B3)',
  },
  general: {
    label: 'General',
    solid: '#9A968E',
    soft: 'rgba(255, 215, 0, 0.16)',
    strip: 'linear-gradient(90deg, #B8860B, #9A968E, #FFF0B3)',
  },
};

// Source → compact label shown in the badge row
const SOURCE_LABELS: Record<string, string> = {
  x: 'X · Twitter',
  hn: 'Hacker News',
  reddit: 'Reddit',
  github: 'GitHub',
  youtube: 'YouTube',
  blog: 'Blog',
  podcast: 'Podcast',
  linkedin: 'LinkedIn',
  gist: 'GitHub Gist',
  producthunt: 'Product Hunt',
  discord: 'Discord',
};

function sourceColor(source: string): string {
  switch (source) {
    case 'x': return '#1d9bf0';
    case 'hn': return '#ff6600';
    case 'reddit': return '#ff4500';
    case 'github': return '#8b949e';
    case 'youtube': return '#ff0033';
    case 'blog': return '#FFD700';
    case 'podcast': return '#8A6D00';
    case 'linkedin': return '#0a66c2';
    case 'gist': return '#8b949e';
    case 'producthunt': return '#da552f';
    case 'discord': return '#5865f2';
    default: return '#64748b';
  }
}

export default function UserStoriesCollage(): React.JSX.Element {
  const [activeCategory, setActiveCategory] = useState<string>('all');
  const [activeSource, setActiveSource] = useState<string>('all');

  const categoryCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const s of allStories) counts[s.category] = (counts[s.category] ?? 0) + 1;
    return counts;
  }, []);

  const sourceCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const s of allStories) counts[s.source] = (counts[s.source] ?? 0) + 1;
    return counts;
  }, []);

  const visible = useMemo(() => {
    return allStories.filter((s) => {
      if (activeCategory !== 'all' && s.category !== activeCategory) return false;
      if (activeSource !== 'all' && s.source !== activeSource) return false;
      return true;
    });
  }, [activeCategory, activeSource]);

  return (
    <div className={styles.wrap}>
      <div className={styles.hero}>
        <h1>User Stories &amp; Use Cases</h1>
        <p>
          What the Thor Agent community is actually building. Every tile
          below links to a real post, issue, video, or gist where someone
          describes how they use Thor &mdash; scraped from X, GitHub, Reddit,
          Hacker News, YouTube, blogs, and podcasts.
        </p>
        <div className={styles.meta}>
          <span><strong>{allStories.length}</strong> stories</span>
          <span><strong>{Object.keys(categoryCounts).length}</strong> categories</span>
          <span><strong>{Object.keys(sourceCounts).length}</strong> sources</span>
        </div>
      </div>

      {/* Category filters */}
      <div className={styles.filters}>
        <button
          type="button"
          className={`${styles.filterBtn} ${activeCategory === 'all' ? styles.filterActive : ''}`}
          onClick={() => setActiveCategory('all')}
        >
          All<span className={styles.filterCount}>{allStories.length}</span>
        </button>
        {Object.entries(CATEGORIES)
          .filter(([key]) => categoryCounts[key])
          .sort((a, b) => (categoryCounts[b[0]] ?? 0) - (categoryCounts[a[0]] ?? 0))
          .map(([key, meta]) => (
            <button
              key={key}
              type="button"
              className={`${styles.filterBtn} ${activeCategory === key ? styles.filterActive : ''}`}
              onClick={() => setActiveCategory(key)}
              style={
                activeCategory === key
                  ? { background: meta.solid, borderColor: meta.solid, color: '#0f172a' }
                  : undefined
              }
            >
              {meta.label}
              <span className={styles.filterCount}>{categoryCounts[key]}</span>
            </button>
          ))}
      </div>

      {/* Source filters — smaller, secondary row */}
      <div className={styles.filters} style={{ marginTop: '-0.75rem' }}>
        <button
          type="button"
          className={`${styles.filterBtn} ${activeSource === 'all' ? styles.filterActive : ''}`}
          onClick={() => setActiveSource('all')}
          style={{ fontSize: '0.72rem' }}
        >
          All sources
        </button>
        {Object.entries(SOURCE_LABELS)
          .filter(([key]) => sourceCounts[key])
          .map(([key, label]) => (
            <button
              key={key}
              type="button"
              className={`${styles.filterBtn} ${activeSource === key ? styles.filterActive : ''}`}
              onClick={() => setActiveSource(key)}
              style={{
                fontSize: '0.72rem',
                ...(activeSource === key
                  ? { background: sourceColor(key), borderColor: sourceColor(key), color: '#fff' }
                  : {}),
              }}
            >
              {label}
              <span className={styles.filterCount}>{sourceCounts[key]}</span>
            </button>
          ))}
      </div>

      {/* Collage grid */}
      {visible.length === 0 ? (
        <div className={styles.empty}>No stories match that filter.</div>
      ) : (
        <div className={styles.grid}>
          {visible.map((s) => {
            const cat = CATEGORIES[s.category] ?? CATEGORIES.general;
            const sizeClass =
              s.size === 'lg' ? styles.tileLg : s.size === 'sm' ? styles.tileSm : styles.tileMd;
            const srcColor = sourceColor(s.source);
            return (
              <a
                key={s.id}
                className={`${styles.tile} ${sizeClass}`}
                href={s.url}
                target="_blank"
                rel="noopener noreferrer"
                style={
                  {
                    '--tile-accent': cat.strip,
                    '--tile-accent-solid': cat.solid,
                    '--tile-accent-soft': cat.soft,
                  } as React.CSSProperties
                }
              >
                <div className={styles.badgeRow}>
                  <span className={styles.sourceBadge}>
                    <span className={styles.sourceIcon} style={{ background: srcColor }} />
                    {SOURCE_LABELS[s.source] ?? s.source}
                  </span>
                  <span className={styles.catTag}>{cat.label}</span>
                </div>
                <h3 className={styles.headline}>{s.headline}</h3>
                <p className={styles.quote}>&ldquo;{s.quote}&rdquo;</p>
                <span className={styles.author}>
                  {s.author}
                  {s.date ? <> &middot; {s.date}</> : null}
                </span>
                <span className={styles.external} aria-hidden="true">↗</span>
              </a>
            );
          })}
        </div>
      )}

      <div className={styles.footer}>
        Built something with Thor?{' '}
        <a
          href="https://github.com/thor726/thor-agent/edit/main/website/src/data/userStories.json"
          target="_blank"
          rel="noopener noreferrer"
        >
          Add your story to this page
        </a>{' '}
        by editing <code>userStories.json</code>, or open a GitHub issue
        and we&apos;ll pick it up.
      </div>
    </div>
  );
}
