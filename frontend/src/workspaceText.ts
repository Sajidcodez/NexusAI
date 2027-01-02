export function workspaceText(text: string): string {
  return text
    .replace(/^\*\*SYNTHETIC [^\n]+\*\*[ \t]*\n?/gmi, '')
    .replace(/\b(?:This is an internal synthetic source, not an authentic external regulation or proof of compliance\. |Examples explain the supplied facts and do not add approved policy terms\. )/g, '')
    .replace(/\bClient identities and account owners below are synthetic\.[ \t]*/g, '')
    .replace(/\ba (?:fictional|synthetic) ([aeiou])/gi, 'an $1')
    .replace(/\b(?:fictional|synthetic)\b[ \t]*/gi, '')
    .trim();
}
