BEGIN;
CREATE DOMAIN required_text AS text CHECK (VALUE ~ '[^[:space:]　]');
CREATE TABLE film (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 source_site required_text NOT NULL, source_id required_text NOT NULL,
 source_url required_text NOT NULL, fetched_at timestamptz NOT NULL,
 title required_text NOT NULL, release_year smallint NOT NULL CHECK (release_year BETWEEN 1 AND 9999),
 synopsis required_text NOT NULL, source_score numeric CHECK (source_score BETWEEN 0 AND 10),
 CHECK (source_site='douban' AND source_score IS NOT NULL),
 UNIQUE (source_site,source_id)
);
CREATE TABLE film_director (
 film_id bigint REFERENCES film ON DELETE CASCADE,
 ordinal smallint CHECK (ordinal>0), director_name required_text NOT NULL,
 PRIMARY KEY (film_id,ordinal)
);
CREATE TABLE tag (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 name required_text UNIQUE NOT NULL CHECK (name=btrim(name))
);
CREATE TABLE film_tag (
 film_id bigint REFERENCES film ON DELETE CASCADE, tag_id bigint REFERENCES tag,
 PRIMARY KEY (film_id,tag_id)
);
CREATE TABLE source_comment (
 film_id bigint REFERENCES film ON DELETE CASCADE, ordinal smallint CHECK (ordinal>0),
 excerpt required_text NOT NULL, source_url required_text NOT NULL, fetched_at timestamptz NOT NULL,
 PRIMARY KEY (film_id,ordinal)
);
CREATE TABLE app_user (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 username text NOT NULL UNIQUE CHECK (username ~ '^[a-z][a-z0-9_]{2,31}$'),
 nickname required_text NOT NULL, password_hash required_text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE auth_session (
 token_hash bytea PRIMARY KEY CHECK (octet_length(token_hash)=32),
 user_id bigint NOT NULL REFERENCES app_user ON DELETE CASCADE,
 expires_at timestamptz NOT NULL
);
CREATE TABLE rating (
 user_id bigint REFERENCES app_user, film_id bigint REFERENCES film,
 stars numeric NOT NULL CHECK (stars BETWEEN 1 AND 5 AND stars=trunc(stars)),
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (user_id,film_id)
);
CREATE TABLE review (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, user_id bigint NOT NULL REFERENCES app_user,
 film_id bigint NOT NULL REFERENCES film, body required_text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (user_id,film_id)
);
CREATE TABLE review_like (
 user_id bigint REFERENCES app_user, review_id bigint REFERENCES review ON DELETE CASCADE,
 PRIMARY KEY (user_id,review_id)
);
-- Author is immutable so a later reassignment cannot circumvent the self-like rule.
CREATE FUNCTION check_review_actor() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_TABLE_NAME = 'review' THEN
   IF NEW.user_id <> OLD.user_id THEN
     RAISE EXCEPTION 'immutable author' USING ERRCODE='23514';
   END IF;
 ELSIF EXISTS (SELECT FROM review WHERE id=NEW.review_id AND user_id=NEW.user_id) THEN
   RAISE EXCEPTION 'self like' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER fixed_author BEFORE UPDATE OF user_id ON review
 FOR EACH ROW EXECUTE FUNCTION check_review_actor();
CREATE TRIGGER other_author BEFORE INSERT OR UPDATE ON review_like
 FOR EACH ROW EXECUTE FUNCTION check_review_actor();
CREATE TABLE watch_mark (
 user_id bigint REFERENCES app_user, film_id bigint REFERENCES film,
 state text NOT NULL CHECK (state IN ('wish','watching','watched')),
 updated_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (user_id,film_id)
);
CREATE TABLE film_list (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, owner_id bigint NOT NULL REFERENCES app_user,
 name required_text NOT NULL, description text NOT NULL DEFAULT '', created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE list_item (
 list_id bigint REFERENCES film_list ON DELETE CASCADE, film_id bigint REFERENCES film,
 reason text NOT NULL DEFAULT '', added_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (list_id,film_id)
);
CREATE TABLE follow (
 follower_id bigint REFERENCES app_user, followee_id bigint REFERENCES app_user,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (follower_id,followee_id), CHECK (follower_id<>followee_id)
);
CREATE INDEX film_title ON film(title);
CREATE INDEX tag_reverse ON film_tag(tag_id,film_id);
CREATE INDEX film_votes ON rating(film_id,stars);
CREATE INDEX film_reviews ON review(film_id,created_at DESC,id DESC);
CREATE INDEX review_votes ON review_like(review_id);
CREATE INDEX user_fans ON follow(followee_id,follower_id);
CREATE INDEX user_lists ON film_list(owner_id);
CREATE INDEX user_sessions ON auth_session(user_id);
CREATE INDEX recent_ratings ON rating(user_id,created_at DESC);
CREATE INDEX recent_reviews ON review(user_id,created_at DESC);

-- No joining on tags, likes or comments before counting.
CREATE VIEW film_stats AS
WITH votes AS (
 SELECT film_id,avg(stars) AS raw_mean,count(*) AS voters,
   count(*) FILTER (WHERE stars=1) AS n1, count(*) FILTER (WHERE stars=2) AS n2,
   count(*) FILTER (WHERE stars=3) AS n3, count(*) FILTER (WHERE stars=4) AS n4,
   count(*) FILTER (WHERE stars=5) AS n5
 FROM rating GROUP BY film_id
)
SELECT f.id AS film_id,raw_mean,round(raw_mean,2) AS mean,coalesce(voters,0) AS voters,
 ARRAY[coalesce(n1,0),coalesce(n2,0),coalesce(n3,0),coalesce(n4,0),coalesce(n5,0)] AS distribution
FROM film f LEFT JOIN votes v ON v.film_id=f.id;

CREATE VIEW film_card AS
 SELECT f.*,s.mean,s.voters,s.distribution,s.raw_mean,
 ARRAY(SELECT name::text FROM film_tag ft JOIN tag t ON ft.tag_id=t.id WHERE ft.film_id=f.id ORDER BY name) AS tags,
 ARRAY(SELECT director_name::text FROM film_director WHERE film_id=f.id ORDER BY ordinal) AS directors
 FROM film f JOIN film_stats s ON f.id=s.film_id;
CREATE VIEW feed_card AS
 SELECT user_id,film_id,r.stars,v.body,greatest(r.created_at,v.created_at) AS published
 FROM rating r FULL JOIN review v USING (user_id,film_id);
COMMIT;
