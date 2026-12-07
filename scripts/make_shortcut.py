"""Write the unsigned iOS Shortcut "Ledger SMS" (a binary plist) to the path given, default ledger-sms.unsigned.shortcut.

  make_shortcut.py OUT                      one file for every phone: iOS asks for the setup as its one import question
  make_shortcut.py OUT --setup-from FILE    the setup {"url": ..., "key": ...} read from FILE is built in: no question

Only a Mac can sign a Shortcut (scripts/sign_shortcut.sh), so the server can't make one per phone. Instead the Mac signs
a stock of "slots", each with its own fresh key built in, and the API hands one out per "Install" tap (households.py).
The generic file is the fallback when the stock runs out: More → Phones copies the setup, the user taps the field, Paste,
Add Shortcut. The setup lives inside the installed shortcut: no iCloud Drive file to save or read
back, no file-access prompt that would stop a "Run Immediately" automation, and the shortcut's name doesn't matter.
Every run, from a Messages automation ("Message Contains" SAR / INR / Rs, Run Immediately) with the message as input,
POSTs {sender, body, received_at: ISO} with "Authorization: Bearer <key>" to its url (/api/ingest/sms/batch).
Sign it on a Mac with scripts/sign_shortcut.sh, which also runs this.
"""
import plistlib
import sys
import uuid

OBJ = '￼'  # where a variable sits inside a text field


def var(uid, name):
    return {'OutputUUID': uid, 'Type': 'ActionOutput', 'OutputName': name}


def attach(v):
    return {'Value': v, 'WFSerializationType': 'WFTextTokenAttachment'}


def text(s, *vars_):
    """Text with each OBJ in s replaced by the next variable."""
    spots, at = {}, -1
    for v in vars_:
        at = s.index(OBJ, at + 1)
        spots[f'{{{len(s[:at].encode("utf-16-le")) // 2}, 1}}'] = v
    return {'Value': {'string': s, 'attachmentsByRange': spots}, 'WFSerializationType': 'WFTextTokenString'}


def fields(**kv):
    return {'Value': {'WFDictionaryFieldValueItems': [{'WFItemType': 0, 'WFKey': text(k), 'WFValue': v} for k, v in kv.items()]},
            'WFSerializationType': 'WFDictionaryFieldValue'}


def action(ident, uid=None, **params):
    if uid:
        params['UUID'] = uid
    return {'WFWorkflowActionIdentifier': 'is.workflow.actions.' + ident, 'WFWorkflowActionParameters': params}


SETUP_QUESTION = 'Paste your Ledger setup (Ledger copied it for you): tap here, then Paste'


def shortcut(setup_text=None):
    setup, parsed, url, key, day = (str(uuid.uuid4()).upper() for _ in range(5))
    message = {'Type': 'ExtensionInput'}
    sender = {'Type': 'ExtensionInput', 'Aggrandizements': [{'Type': 'WFPropertyVariableAggrandizement', 'PropertyName': 'Sender'}]}
    actions = [
        action('gettext', setup, WFTextActionText=setup_text or ''),  # else filled by the import question when it is added
        action('detect.dictionary', parsed, WFInput=attach(var(setup, 'Text'))),
        action('getvalueforkey', url, WFInput=attach(var(parsed, 'Dictionary')), WFDictionaryKey='url'),
        action('getvalueforkey', key, WFInput=attach(var(parsed, 'Dictionary')), WFDictionaryKey='key'),
        action('format.date', day, WFDateFormatStyle='ISO 8601', WFISO8601IncludeTime=True,
               WFDate=text(OBJ, {'Type': 'CurrentDate'})),  # a bare attachment imports as an empty Date field on iOS
        action('downloadurl', None, WFURL=text(OBJ, var(url, 'Dictionary Value')), WFHTTPMethod='POST', ShowHeaders=True,
               WFHTTPHeaders=fields(Authorization=text('Bearer ' + OBJ, var(key, 'Dictionary Value'))),
               WFHTTPBodyType='JSON',
               WFJSONValues=fields(sender=text(OBJ, sender), body=text(OBJ, message), received_at=text(OBJ, var(day, 'Formatted Date')))),
        action('nothing'),  # end with no output, so nothing is shown and no app is opened: it just finishes in the background
    ]
    return {
        'WFWorkflowActions': actions,
        'WFWorkflowImportQuestions': [] if setup_text else [{'ActionIndex': 0, 'Category': 'Parameter', 'ParameterKey': 'WFTextActionText',
                                                             'DefaultValue': '', 'Text': SETUP_QUESTION}],
        'WFWorkflowInputContentItemClasses': ['WFStringContentItem', 'WFGenericFileContentItem'],
        'WFWorkflowHasShortcutInputVariables': True,
        'WFWorkflowIcon': {'WFWorkflowIconStartColor': 4282601983, 'WFWorkflowIconGlyphNumber': 59511},
        'WFWorkflowClientVersion': '2302.0.4',
        'WFWorkflowMinimumClientVersion': 900,
        'WFWorkflowMinimumClientVersionString': '900',
        'WFWorkflowTypes': [],
        'WFWorkflowOutputContentItemClasses': [],
    }


if __name__ == '__main__':
    args = sys.argv[1:]
    out = args[0] if args else 'ledger-sms.unsigned.shortcut'
    setup_text = open(args[2]).read().strip() if args[1:2] == ['--setup-from'] else None  # a file, so the key never sits in argv
    with open(out, 'wb') as f:
        plistlib.dump(shortcut(setup_text), f, fmt=plistlib.FMT_BINARY)
    print(out)
