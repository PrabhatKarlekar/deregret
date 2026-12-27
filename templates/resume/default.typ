// Single-column, ATS-parseable Typst resume template.
// Reads structured un-escaped JSON directly (`tailored_resume.json`),
// so symbols like ₹, %, &, _, #, $, ~, ^, and backslashes render verbatim.

#let data = json("tailored_resume.json")
#let ident = data.identity

#set document(
  title: ident.full_name,
  author: ident.full_name,
)
#set page(
  paper: "a4",
  margin: (left: 0.45in, right: 0.45in, top: 0.34in, bottom: 0.32in),
)
#set text(size: 9.5pt)
#set par(leading: 0.48em, spacing: 0.5em)
#show link: it => it

#let section-heading(title) = {
  v(4pt)
  text(size: 9.8pt, weight: "bold")[#upper(title)]
  v(-5pt)
  line(length: 100%, stroke: 0.55pt + black)
  v(2pt)
}

// Header
#align(center)[
  #text(size: 16pt, weight: "bold")[#upper(ident.full_name)]
  #v(1.5pt)
  #let parts = (
    ident.city + ", " + ident.country,
    ident.phone,
    link("mailto:" + ident.email)[#ident.email],
  )
  #if ident.at("linkedin_url", default: "") != "" {
    parts.push(link(ident.linkedin_url)[LinkedIn])
  }
  #if ident.at("github_url", default: "") != "" {
    parts.push(link(ident.github_url)[GitHub])
  }
  #if ident.at("portfolio_url", default: "") != "" {
    parts.push(link(ident.portfolio_url)[Portfolio])
  }
  #if ident.at("scholar_url", default: "") != "" {
    parts.push(link(ident.scholar_url)[Scholar])
  }
  #text(size: 8.6pt)[#parts.join(" · ")]
]
#v(-2pt)

// Optional Summary
#if data.at("summary", default: "") != "" {
  section-heading("Summary")
  text(size: 9pt)[#data.summary]
}

// Technical Skills
#let skill_cats = data.at("skill_categories", default: (:))
#let all_skills = data.at("all_skills", default: ())
#if skill_cats.len() > 0 or all_skills.len() > 0 {
  section-heading("Technical Skills")
  if skill_cats.len() > 0 {
    for (cat, items) in skill_cats {
      par(spacing: 0.35em)[#text(size: 8.8pt)[*#cat:* #items.join(", ")]]
    }
  } else {
    text(size: 8.8pt)[#all_skills.join(", ")]
  }
}

// Experience
#let experiences = data.at("experience", default: ())
#if experiences.len() > 0 {
  section-heading("Experience")
  for role in experiences {
    grid(
      columns: (1fr, auto),
      row-gutter: 1.5pt,
      [#text(size: 9.2pt, weight: "bold")[#role.title]],
      [#text(size: 9pt, weight: "bold")[#role.start_date -- #role.end_date]],
      [#text(size: 8.8pt, style: "italic")[#role.employer]],
      [#text(size: 8.8pt, style: "italic")[#role.location]],
    )
    v(-2pt)
    list(
      indent: 0.4em,
      body-indent: 0.45em,
      spacing: 0.35em,
      ..role.bullets.map(b => text(size: 8.8pt)[#b]),
    )
    v(1.5pt)
  }
}

// Projects
#let projects = data.at("projects", default: ())
#if projects.len() > 0 {
  section-heading("Research & Projects")
  for proj in projects {
    let header_parts = ([#text(size: 8.8pt, weight: "bold")[#proj.name]],)
    if proj.at("tech_stack", default: "") != "" {
      header_parts.push([#text(size: 8.5pt, style: "italic")[#proj.tech_stack]])
    }
    if proj.at("url", default: "") != "" {
      header_parts.push(link(proj.url)[#text(size: 8.5pt)[Demo]])
    }
    grid(
      columns: (1fr, auto),
      [#header_parts.join(" | ")],
      [#text(size: 8.5pt, weight: "bold")[#proj.at("date", default: "")]],
    )
    if proj.at("bullets", default: ()).len() > 0 {
      v(-2pt)
      list(
        indent: 0.4em,
        body-indent: 0.45em,
        spacing: 0.35em,
        ..proj.bullets.map(b => text(size: 8.8pt)[#b]),
      )
    }
    v(1.5pt)
  }
}

// Publications
#let pubs = data.at("publications", default: ())
#if pubs.len() > 0 {
  section-heading("Publications")
  list(
    indent: 0.4em,
    body-indent: 0.45em,
    spacing: 0.35em,
    ..pubs.map(pub => {
      let line = [#text(size: 8.8pt, weight: "bold")[#pub.title]]
      if pub.at("venue", default: "") != "" {
        line = [#line — #text(size: 8.8pt)[#pub.venue]]
      }
      if pub.at("year", default: "") != "" {
        line = [#line #text(size: 8.8pt)[(#pub.year)]]
      }
      if pub.at("status", default: "") != "" {
        line = [#line #text(size: 8.6pt)[[#pub.status]]]
      }
      line
    }),
  )
}

// Education
#let edu_list = data.at("education", default: ())
#if edu_list.len() > 0 {
  section-heading("Education")
  for edu in edu_list {
    grid(
      columns: (1fr, auto),
      row-gutter: 1.5pt,
      [#text(size: 9pt, weight: "bold")[#edu.degree]],
      [#text(size: 8.8pt, weight: "bold")[#edu.graduation_year]],
      [#text(size: 8.8pt, style: "italic")[#edu.institution]],
      [],
    )
    v(1pt)
  }
}

// Certifications
#let certs = data.at("certifications", default: ())
#if certs.len() > 0 {
  section-heading("Certifications & Training")
  list(
    indent: 0.4em,
    body-indent: 0.45em,
    spacing: 0.3em,
    ..certs.map(cert => grid(
      columns: (1fr, auto),
      [#text(size: 8.6pt)[*#cert.issuer:* #cert.name]],
      [#text(size: 8.5pt, style: "italic")[#cert.at("date", default: "")]],
    )),
  )
}
