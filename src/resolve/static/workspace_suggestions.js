// Build empty-state examples only from data returned for the active workspace.
globalThis.resolveWorkspaceSuggestions = function resolveWorkspaceSuggestions(leads, records, qualifications) {
  const firstLead = leads[0]?.id;
  const notFit = qualifications.find((lead) => lead.outcome === "not_fit");
  const qualified = qualifications.find((lead) => lead.outcome === "fit");
  const matchingRecord = records.find((record) => record.lead_id === firstLead) ?? records[0];
  return [
    firstLead
      ? `Qualify lead ${firstLead} and cite the playbook.`
      : "Qualify a lead and cite the playbook.",
    notFit
      ? `Why is ${notFit.id} not a fit?`
      : qualified
        ? `Why is ${qualified.id} a fit?`
      : "Explain why a lead does or does not fit the workspace ICP.",
    matchingRecord
      ? `Draft a CRM update for ${matchingRecord.id} with the new title VP of Sales.`
      : firstLead
        ? `Prepare a CRM proposal for lead ${firstLead}.`
        : "Prepare a CRM proposal for a lead.",
  ];
};
