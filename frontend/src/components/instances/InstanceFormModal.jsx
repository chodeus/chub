import { useState } from 'react';
import { Modal } from '../ui';
import { Button } from '../ui/button/Button';
import { FieldRegistry } from '../fields/FieldRegistry';
import { useToast } from '../../contexts/ToastContext';
import { instancesAPI } from '../../utils/api/instances';
import { INSTANCE_SCHEMA } from '../../utils/constants/instance_schema';
import { humanize } from '../../utils/tools';

/** Adds an instance, or edits `saved`; onSaved gets the form once the connection test and the save pass. */
export const InstanceFormModal = ({ serviceType, saved, onClose, onSaved }) => {
    const toast = useToast();
    const isEdit = !!saved;
    const [formData, setFormData] = useState(saved || {});
    const [formErrors, setFormErrors] = useState({});
    const [isTesting, setIsTesting] = useState(false);
    const [isSaving, setIsSaving] = useState(false);
    const isBusy = isTesting || isSaving;
    const fields = INSTANCE_SCHEMA.filter(
        field => !field.serviceTypes || field.serviceTypes.includes(serviceType)
    );

    const validateForm = () => {
        const errors = {};
        fields.forEach(field => {
            if (field.required && !formData[field.key]) {
                errors[field.key] = `${field.label} is required`;
            }
        });
        setFormErrors(errors);
        return Object.keys(errors).length === 0;
    };

    const handleFieldChange = (fieldKey, value) => {
        setFormData(prev => ({ ...prev, [fieldKey]: value }));
        setFormErrors(prev => {
            const newErrors = { ...prev };
            delete newErrors[fieldKey];
            return newErrors;
        });
    };

    const handleSubmit = async () => {
        if (!validateForm()) {
            toast.error('Please fill in all required fields');
            return;
        }

        const instanceData = {
            service: serviceType,
            name: formData.name,
            url: formData.url,
            api: formData.api,
        };
        try {
            setIsTesting(true);
            const testResult = await instancesAPI.testInstanceConfig(instanceData);
            setIsTesting(false);
            if (!testResult) return;

            setIsSaving(true);
            instanceData.webhook_force_reupload = !!formData.webhook_force_reupload;
            const result = isEdit
                ? await instancesAPI.updateInstance(saved.name, instanceData)
                : await instancesAPI.createInstance(instanceData);

            if (result?.data?.refs_kept) toast.warning(result.message);
            else
                toast.success(
                    `Instance ${isEdit ? 'updated' : 'added'} successfully: ${formData.name}`
                );
            onSaved(formData);
        } catch (error) {
            setIsTesting(false);
            setIsSaving(false);
            console.error('Instance save error:', error);
            toast.error(error.message || `Failed to ${isEdit ? 'update' : 'add'} instance`);
        }
    };

    return (
        <Modal isOpen closable={!isBusy} onClose={onClose} size="medium">
            <Modal.Header>
                {isEdit ? 'Edit' : 'Add'} {humanize(serviceType)} Instance
            </Modal.Header>
            <Modal.Body>
                <div className="flex flex-col gap-4">
                    {fields.map(field => {
                        const FieldComponent = FieldRegistry.getField(field.type);
                        const isToggle = field.type === 'toggle' || field.type === 'check_box';
                        // Reveal reads the SAVED instance, by its stored name, not the name typed here.
                        const secretField =
                            field.type === 'password' && isEdit
                                ? {
                                      ...field,
                                      secretPath: `instances.${serviceType}.${saved.name}.${field.key}`,
                                  }
                                : field;
                        return (
                            <FieldComponent
                                key={field.key}
                                field={secretField}
                                value={isToggle ? !!formData[field.key] : formData[field.key] || ''}
                                onChange={value => handleFieldChange(field.key, value)}
                                errorMessage={formErrors[field.key]}
                                highlightInvalid={!!formErrors[field.key]}
                            />
                        );
                    })}
                </div>
            </Modal.Body>
            <Modal.Footer>
                <Button variant="secondary" onClick={onClose} disabled={isBusy}>
                    Cancel
                </Button>
                <Button variant="primary" onClick={handleSubmit} disabled={isBusy}>
                    {isTesting
                        ? 'Testing...'
                        : isSaving
                          ? 'Saving...'
                          : isEdit
                            ? 'Save Changes'
                            : 'Add Instance'}
                </Button>
            </Modal.Footer>
        </Modal>
    );
};
