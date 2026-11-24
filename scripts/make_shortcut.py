"""Write the unsigned iOS Shortcut "Ledger SMS" (a binary plist) to the path given, default ledger-sms.unsigned.shortcut.

It holds no key and asks nothing on install, so one signed file serves every phone. "Connect this iPhone" (More →
Phones) runs it with the setup {"url": ..., "key": ...} as text input (shortcuts://run-shortcut?name=Ledger%20SMS&input=text&text=...):
it saves that to Shortcuts/ledger.json in iCloud Drive and stops. Every other run, from a Messages automation
("Message Contains" SAR / INR / Rs, Run Immediately) with the message as input, reads ledger.json and POSTs
{sender, body, received_at: ISO} with "Authorization: Bearer <key>" to its url (/api/ingest/sms/batch).
The file must be named "Ledger SMS" on the phone (api/households.py SHORTCUT_NAME). Sign it on a Mac with
scripts/sign_shortcut.sh, which also runs this.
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


SETUP_FILE = 'ledger.json'


def shortcut():
    group, setup, parsed, url, key, day = (str(uuid.uuid4()).upper() for _ in range(6))
    message = {'Type': 'ExtensionInput'}
    sender = {'Type': 'ExtensionInput', 'Aggrandizements': [{'Type': 'WFPropertyVariableAggrandizement', 'PropertyName': 'Sender'}]}
    actions = [
        # the setup from "Connect this iPhone": keep it and stop (a bank SMS never holds '"key":')
        action('conditional', None, GroupingIdentifier=group, WFControlFlowMode=0, WFCondition=99,  # 99: contains
               WFInput={'Type': 'Variable', 'Variable': attach(message)}, WFConditionalActionString='"key":'),
        action('documentpicker.save', None, WFInput=attach(message), WFAskWhereToSave=False, WFFileDestinationPath=SETUP_FILE,
               WFSaveFileOverwrite=True),
        action('alert', None, WFAlertActionTitle='Connected', WFAlertActionMessage='Bank SMS on this iPhone now go to Ledger.',
               WFAlertActionCancelButtonShown=False),
        action('exit'),
        action('conditional', None, GroupingIdentifier=group, WFControlFlowMode=2),
        action('documentpicker.open', setup, WFGetFilePath=SETUP_FILE, WFShowFilePicker=False, WFFileErrorIfNotFound=True),
        action('detect.dictionary', parsed, WFInput=attach(var(setup, 'File'))),
        action('getvalueforkey', url, WFInput=attach(var(parsed, 'Dictionary')), WFDictionaryKey='url'),
        action('getvalueforkey', key, WFInput=attach(var(parsed, 'Dictionary')), WFDictionaryKey='key'),
        action('format.date', day, WFDateFormatStyle='ISO 8601', WFISO8601IncludeTime=True,
               WFDate=attach({'Type': 'CurrentDate'})),
        action('downloadurl', None, WFURL=text(OBJ, var(url, 'Dictionary Value')), WFHTTPMethod='POST', ShowHeaders=True,
               WFHTTPHeaders=fields(Authorization=text('Bearer ' + OBJ, var(key, 'Dictionary Value'))),
               WFHTTPBodyType='JSON',
               WFJSONValues=fields(sender=text(OBJ, sender), body=text(OBJ, message), received_at=text(OBJ, var(day, 'Formatted Date')))),
    ]
    return {
        'WFWorkflowActions': actions,
        'WFWorkflowImportQuestions': [],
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
    out = sys.argv[1] if len(sys.argv) > 1 else 'ledger-sms.unsigned.shortcut'
    with open(out, 'wb') as f:
        plistlib.dump(shortcut(), f, fmt=plistlib.FMT_BINARY)
    print(out)
