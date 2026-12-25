'use strict';
// Classify inbound oneM2M notifications (security-config.md#callback-trust).
// PENDING PLATFORM VERIFICATION (A + B): exact m2m:sgn shape of the selected OM2M build.
// The body is a hint only; control data is always re-read from the configured CSE.

function classify(body) {
  const sgn = body && typeof body === 'object' ? body['m2m:sgn'] : undefined;
  if (!sgn || typeof sgn !== 'object') return { kind: 'invalid' };
  if (sgn.vrq === true || sgn['m2m:vrq'] === true) return { kind: 'verification' };
  const nev = sgn.nev || sgn['m2m:nev'];
  if (!nev || typeof nev !== 'object') return { kind: 'invalid' };
  // A structured reference to the created CIN, if the build provides one (to verify with A).
  const rep = nev.rep || nev['m2m:rep'];
  const cin = rep && typeof rep === 'object' ? (rep['m2m:cin'] || rep.cin || rep) : null;
  const ref = cin && typeof cin.ri === 'string' ? cin.ri : null;
  return { kind: 'event', ref };
}

module.exports = { classify };
