-- Description en français des tables et colonnes de Chinook (phase 6.1), appliquée après le
-- chargement par « python -m app.admin load-chinook ». C'est ce que le LLM verra du schéma :
-- la qualité du SQL généré en dépend. Les valeurs des données restent en anglais.

COMMENT ON TABLE artist IS 'Artistes et groupes du catalogue.';
COMMENT ON COLUMN artist.artist_id IS 'Identifiant de l''artiste.';
COMMENT ON COLUMN artist.name IS 'Nom de l''artiste ou du groupe (ex. ''AC/DC'', ''Miles Davis'').';

COMMENT ON TABLE album IS 'Albums du catalogue, chacun d''un seul artiste.';
COMMENT ON COLUMN album.album_id IS 'Identifiant de l''album.';
COMMENT ON COLUMN album.title IS 'Titre de l''album.';
COMMENT ON COLUMN album.artist_id IS 'Artiste de l''album (artist.artist_id).';

COMMENT ON TABLE genre IS 'Genres musicaux (ex. ''Rock'', ''Jazz'', ''Metal'', ''Latin'').';
COMMENT ON COLUMN genre.genre_id IS 'Identifiant du genre.';
COMMENT ON COLUMN genre.name IS 'Nom du genre, en anglais.';

COMMENT ON TABLE media_type IS 'Formats des fichiers vendus (ex. ''MPEG audio file'', ''Protected AAC audio file'', ''Protected MPEG-4 video file'').';
COMMENT ON COLUMN media_type.media_type_id IS 'Identifiant du format.';
COMMENT ON COLUMN media_type.name IS 'Nom du format, en anglais.';

COMMENT ON TABLE track IS 'Morceaux (et quelques vidéos) vendus à l''unité.';
COMMENT ON COLUMN track.track_id IS 'Identifiant du morceau.';
COMMENT ON COLUMN track.name IS 'Titre du morceau.';
COMMENT ON COLUMN track.album_id IS 'Album du morceau (album.album_id) ; peut être vide.';
COMMENT ON COLUMN track.media_type_id IS 'Format du fichier (media_type.media_type_id).';
COMMENT ON COLUMN track.genre_id IS 'Genre du morceau (genre.genre_id) ; peut être vide.';
COMMENT ON COLUMN track.composer IS 'Compositeur(s), texte libre ; souvent vide.';
COMMENT ON COLUMN track.milliseconds IS 'Durée en millisecondes (diviser par 60000 pour des minutes).';
COMMENT ON COLUMN track.bytes IS 'Taille du fichier en octets.';
COMMENT ON COLUMN track.unit_price IS 'Prix catalogue d''un achat, en dollars (0.99 ou 1.99).';

COMMENT ON TABLE playlist IS 'Listes de lecture (ex. ''Music'', ''Movies'', ''90’s Music'').';
COMMENT ON COLUMN playlist.playlist_id IS 'Identifiant de la liste.';
COMMENT ON COLUMN playlist.name IS 'Nom de la liste ; plusieurs listes peuvent porter le même nom.';

COMMENT ON TABLE playlist_track IS 'Morceaux de chaque liste de lecture (table de liaison).';
COMMENT ON COLUMN playlist_track.playlist_id IS 'Liste de lecture (playlist.playlist_id).';
COMMENT ON COLUMN playlist_track.track_id IS 'Morceau (track.track_id).';

COMMENT ON TABLE employee IS 'Employés du disquaire (données RH : coordonnées, dates de naissance et d''embauche).';
COMMENT ON COLUMN employee.employee_id IS 'Identifiant de l''employé.';
COMMENT ON COLUMN employee.last_name IS 'Nom de famille.';
COMMENT ON COLUMN employee.first_name IS 'Prénom.';
COMMENT ON COLUMN employee.title IS 'Poste, en anglais (ex. ''General Manager'', ''Sales Support Agent'', ''IT Staff'').';
COMMENT ON COLUMN employee.reports_to IS 'Responsable hiérarchique (employee.employee_id) ; vide pour le directeur.';
COMMENT ON COLUMN employee.birth_date IS 'Date de naissance.';
COMMENT ON COLUMN employee.hire_date IS 'Date d''embauche.';
COMMENT ON COLUMN employee.address IS 'Adresse postale.';
COMMENT ON COLUMN employee.city IS 'Ville.';
COMMENT ON COLUMN employee.state IS 'Province ou état (code, ex. ''AB'').';
COMMENT ON COLUMN employee.country IS 'Pays, en anglais (tous ''Canada'').';
COMMENT ON COLUMN employee.postal_code IS 'Code postal.';
COMMENT ON COLUMN employee.phone IS 'Téléphone.';
COMMENT ON COLUMN employee.fax IS 'Fax.';
COMMENT ON COLUMN employee.email IS 'Adresse électronique professionnelle.';

COMMENT ON TABLE customer IS 'Clients, chacun suivi par un employé du support.';
COMMENT ON COLUMN customer.customer_id IS 'Identifiant du client.';
COMMENT ON COLUMN customer.first_name IS 'Prénom.';
COMMENT ON COLUMN customer.last_name IS 'Nom de famille.';
COMMENT ON COLUMN customer.company IS 'Entreprise ; vide pour un particulier.';
COMMENT ON COLUMN customer.address IS 'Adresse postale.';
COMMENT ON COLUMN customer.city IS 'Ville.';
COMMENT ON COLUMN customer.state IS 'État ou région (code) ; souvent vide hors Amérique.';
COMMENT ON COLUMN customer.country IS 'Pays, en anglais (ex. ''USA'', ''France'', ''Germany'', ''Brazil'').';
COMMENT ON COLUMN customer.postal_code IS 'Code postal.';
COMMENT ON COLUMN customer.phone IS 'Téléphone.';
COMMENT ON COLUMN customer.fax IS 'Fax.';
COMMENT ON COLUMN customer.email IS 'Adresse électronique.';
COMMENT ON COLUMN customer.support_rep_id IS 'Employé du support qui suit le client (employee.employee_id).';

COMMENT ON TABLE invoice IS 'Factures : une par commande d''un client, de 2021 à 2025.';
COMMENT ON COLUMN invoice.invoice_id IS 'Identifiant de la facture.';
COMMENT ON COLUMN invoice.customer_id IS 'Client facturé (customer.customer_id).';
COMMENT ON COLUMN invoice.invoice_date IS 'Date de la facture.';
COMMENT ON COLUMN invoice.billing_address IS 'Adresse de facturation.';
COMMENT ON COLUMN invoice.billing_city IS 'Ville de facturation.';
COMMENT ON COLUMN invoice.billing_state IS 'État ou région de facturation ; souvent vide.';
COMMENT ON COLUMN invoice.billing_country IS 'Pays de facturation, en anglais (ex. ''USA'', ''France'').';
COMMENT ON COLUMN invoice.billing_postal_code IS 'Code postal de facturation.';
COMMENT ON COLUMN invoice.total IS 'Montant total de la facture, en dollars (somme de ses lignes).';

COMMENT ON TABLE invoice_line IS 'Lignes de facture : un morceau acheté par ligne.';
COMMENT ON COLUMN invoice_line.invoice_line_id IS 'Identifiant de la ligne.';
COMMENT ON COLUMN invoice_line.invoice_id IS 'Facture (invoice.invoice_id).';
COMMENT ON COLUMN invoice_line.track_id IS 'Morceau acheté (track.track_id).';
COMMENT ON COLUMN invoice_line.unit_price IS 'Prix payé pour le morceau, en dollars.';
COMMENT ON COLUMN invoice_line.quantity IS 'Quantité (toujours 1 dans les données).';
