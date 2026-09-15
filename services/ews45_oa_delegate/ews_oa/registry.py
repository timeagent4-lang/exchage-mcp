"""The upstream 28-tool vocabulary, wrapped in one strict OA input contract."""
from copy import deepcopy

from ewsmcp.tools import mail_read, calendar_people, tasks, writes


def specs():
    return {s.name: s for s in [*mail_read.TOOLS, *calendar_people.TOOLS, *tasks.TOOLS, *writes.TOOLS]}


def public_tools():
    result = []
    for spec in specs().values():
        params = deepcopy(spec.input_schema)
        business_required = params.get('required', [])
        params['required'] = ['lanid', 'name']
        params['properties'].update({
            'lanid': {'type':'string', 'minLength':1, 'maxLength':128},
            'name': {'type':'string', 'minLength':1, 'maxLength':128},
        })
        description = spec.description + ' OA verification is required on every call; mailbox comes only from OA.'
        if spec.side_effect_class != 'read':
            params['properties'].update({
                'confirm_token': {'type':'string', 'maxLength':2048,
                    'description':'Return the preview token unchanged to execute the identical operation.'},
                'operation_id': {'type':'string', 'maxLength':128,
                    'description':'With identity only: query a receipt without repeating any write.'},
            })
            params['anyOf'] = [{'required': business_required}, {'required':['operation_id']}]
            description += ' Writes return an operation_id. Query it after an uncertain response; never blindly retry.'
        else:
            params['required'] += business_required
        if spec.name == 'delete_messages':
            params['properties']['disposition']['enum'] = ['trash']
            description = 'Move ordinary mail to DeletedItems only; soft/permanent delete is prohibited. ' + description
        result.append({'name': spec.name, 'description': description,
                       'inputSchema': {'type':'object', 'properties': {'params':params},
                                       'required':['params'], 'additionalProperties':False}})
    return result
